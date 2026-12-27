"""Sorgu süre ve satır limiti testleri."""

import time

import pytest

from nl2sql.db.connection import open_readonly
from nl2sql.db.executor import QueryError, QueryTimeoutError, run_query

pytestmark = pytest.mark.security

TIMEOUT = 0.5

INFINITE_CTE = "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r) SELECT COUNT(*) FROM r"
# ~6.4 milyar satırlık kartezyen çarpım üzerinde sayım
HUGE_AGGREGATE = "SELECT COUNT(*) FROM orders, order_items, customers"
# Çok sayıda satır döndüren sorgu
HUGE_ROWS = "SELECT o.order_id, oi.order_item_id FROM orders o, order_items oi"


@pytest.fixture
def conn(dev_db_path):
    c = open_readonly(dev_db_path)
    yield c
    c.close()


# --------------------------------------------------------------------------- #
# Süre limiti
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("sql", [INFINITE_CTE, HUGE_AGGREGATE])
def test_long_query_is_interrupted(conn, sql):
    t0 = time.monotonic()
    with pytest.raises(QueryTimeoutError):
        run_query(conn, sql, max_rows=10, timeout_s=TIMEOUT)
    assert time.monotonic() - t0 < TIMEOUT + 1.0, "Query was not interrupted in time"


def test_timeout_is_a_query_error(conn):
    """Zaman aşımı da bir QueryError'dur."""
    with pytest.raises(QueryError):
        run_query(conn, INFINITE_CTE, max_rows=10, timeout_s=TIMEOUT)


def test_connection_usable_after_timeout(conn):
    with pytest.raises(QueryTimeoutError):
        run_query(conn, INFINITE_CTE, max_rows=10, timeout_s=TIMEOUT)
    r = run_query(conn, "SELECT COUNT(*) FROM orders", max_rows=10, timeout_s=TIMEOUT)
    assert r.rows[0][0] > 0


def test_progress_handler_removed_after_query(conn):
    """Süre limiti sorgudan sonra bağlantıdan kaldırılır."""
    run_query(conn, "SELECT 1", max_rows=1, timeout_s=0.1)
    time.sleep(0.15)
    assert conn.execute("SELECT COUNT(*) FROM orders, order_items").fetchone()[0] > 0


def test_progress_handler_removed_after_error(conn):
    with pytest.raises(QueryError):
        run_query(conn, "SELECT * FROM yok_boyle_tablo", max_rows=1, timeout_s=0.1)
    time.sleep(0.15)
    assert conn.execute("SELECT COUNT(*) FROM orders, order_items").fetchone()[0] > 0


def test_timeout_is_per_query_not_cumulative(conn):
    for _ in range(5):
        r = run_query(conn, "SELECT COUNT(*) FROM order_items", max_rows=1, timeout_s=TIMEOUT)
        assert r.rows[0][0] > 0


# --------------------------------------------------------------------------- #
# Satır limiti
# --------------------------------------------------------------------------- #
def test_huge_result_is_truncated_quickly(conn):
    t0 = time.monotonic()
    r = run_query(conn, HUGE_ROWS, max_rows=100, timeout_s=5)
    assert r.truncated is True
    assert len(r.rows) == 100
    assert time.monotonic() - t0 < 1.0, "The full result may be loaded into memory"


def test_exactly_limit_rows_not_truncated(conn):
    r = run_query(conn, "SELECT category_id FROM categories", max_rows=13, timeout_s=TIMEOUT)
    assert len(r.rows) == 13 and r.truncated is False


def test_limit_plus_one_is_truncated(conn):
    r = run_query(conn, "SELECT category_id FROM categories", max_rows=12, timeout_s=TIMEOUT)
    assert len(r.rows) == 12 and r.truncated is True


def test_empty_result(conn):
    r = run_query(conn, "SELECT * FROM orders WHERE 1=0", max_rows=10, timeout_s=TIMEOUT)
    assert r.rows == [] and r.truncated is False
    assert "order_id" in r.columns


# --------------------------------------------------------------------------- #
# Sonuç biçimi ve hatalar
# --------------------------------------------------------------------------- #
def test_result_shape(conn):
    r = run_query(
        conn,
        "SELECT status, COUNT(*) AS n FROM orders GROUP BY status ORDER BY status",
        max_rows=10,
        timeout_s=TIMEOUT,
    )
    assert r.columns == ["status", "n"]
    assert all(isinstance(row, list) for row in r.rows)
    assert r.elapsed_s >= 0


def test_syntax_error_wrapped_with_message(conn):
    with pytest.raises(QueryError) as ei:
        run_query(conn, "SELEC * FROM orders", max_rows=1, timeout_s=TIMEOUT)
    assert "syntax" in str(ei.value).lower()


def test_blocked_write_surfaces_as_query_error(conn):
    with pytest.raises(QueryError) as ei:
        run_query(conn, "DELETE FROM orders", max_rows=1, timeout_s=TIMEOUT)
    assert not isinstance(ei.value, QueryTimeoutError)


@pytest.mark.parametrize("kwargs", [{"max_rows": 0, "timeout_s": 1}, {"max_rows": 1, "timeout_s": 0}])
def test_invalid_limits_rejected(conn, kwargs):
    with pytest.raises(ValueError):
        run_query(conn, "SELECT 1", **kwargs)
