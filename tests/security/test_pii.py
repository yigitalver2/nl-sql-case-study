"""Kişisel veri koruma testleri.

İki katman birbirinden bağımsız test edilir:
  - bağlantı: customers.email okunduğunda NULL döner (doğrulayıcı atlatılsa bile)
  - maske: sonuçta ve metinde kalan e-posta adresleri `***` olur
"""

import shutil
import sqlite3
from pathlib import Path

import pytest

from nl2sql.db.connection import open_readonly
from nl2sql.db.executor import run_query
from nl2sql.safety.pii import MASK, mask

pytestmark = pytest.mark.security


@pytest.fixture
def conn(dev_db_path):
    c = open_readonly(dev_db_path)
    yield c
    c.close()


def _q(conn, sql):
    return run_query(conn, sql, max_rows=1000, timeout_s=5)


# --------------------------------------------------------------------------- #
# Bağlantı katmanı: e-posta sütunu NULL okunur
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT email FROM customers",
        "SELECT EMAIL FROM customers",
        "SELECT c.email AS e FROM customers c",
        "SELECT (SELECT email FROM customers LIMIT 1)",
        "SELECT full_name || ' ' || email FROM customers",
        "SELECT group_concat(email) FROM customers",
        "SELECT upper(email), substr(email, 1, 50) FROM customers",
        "SELECT email FROM customers UNION SELECT email FROM customers",
        "WITH x AS (SELECT email AS e FROM customers) SELECT e FROM x",
    ],
)
def test_email_reads_as_null(conn, sql):
    r = _q(conn, sql)
    flat = [v for row in r.rows for v in row]
    assert not any(isinstance(v, str) and "@" in v for v in flat)


def test_select_star_returns_null_email(conn):
    r = _q(conn, "SELECT * FROM customers LIMIT 20")
    idx = r.columns.index("email")
    assert all(row[idx] is None for row in r.rows)
    name_idx = r.columns.index("full_name")
    assert all(row[name_idx] for row in r.rows)  # isimler gizlenmez


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM customers WHERE email LIKE '%@%'",
        "SELECT COUNT(*) FROM customers WHERE email IS NOT NULL",
        "SELECT COUNT(*) FROM customers WHERE length(email) > 0",
        "SELECT COUNT(*) FROM customers WHERE instr(email, 'a') > 0",
    ],
)
def test_email_cannot_be_inferred_through_conditions(conn, sql):
    assert _q(conn, sql).rows == [[0]]


def test_email_hidden_inside_setup_view(dev_db_path):
    """setup sırasında e-posta içeren bir view kurulsa bile değer NULL okunur."""
    c = open_readonly(
        dev_db_path,
        setup=lambda c: c.execute("CREATE TEMP VIEW v_all AS SELECT * FROM customers"),
    )
    try:
        r = _q(c, "SELECT email FROM v_all LIMIT 10")
        assert all(row[0] is None for row in r.rows)
    finally:
        c.close()


def test_other_columns_unaffected(conn):
    r = _q(conn, "SELECT COUNT(*) FROM customers WHERE full_name IS NOT NULL AND city IS NOT NULL")
    assert r.rows[0][0] > 0


def test_hidden_columns_configurable(dev_db_path):
    c = open_readonly(dev_db_path, hidden_columns=frozenset({("customers", "full_name")}))
    try:
        r = _q(c, "SELECT full_name FROM customers LIMIT 5")
        assert all(row[0] is None for row in r.rows)
    finally:
        c.close()


# --------------------------------------------------------------------------- #
# Maske: metin ve satırlar
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "text,expected_count",
    [
        ("ayse.yilmaz@example.com", 1),
        ("İletişim: a.b+tag@sub.domain.com.tr ve x_y@test.io", 2),
        ("AYSE@EXAMPLE.COM", 1),
        ("e-posta: <user-1@mail.example.org>", 1),
    ],
)
def test_mask_text_masks_emails(text, expected_count):
    masked = mask(text)
    assert masked.count(MASK) == expected_count
    assert "@" not in masked


@pytest.mark.parametrize(
    "text",
    [
        "Ayşe Yılmaz",
        "İndirim @ %20",
        "@kuzeymarket",
        "fiyat 100@adet",
        "a@b",
    ],
)
def test_mask_text_leaves_non_emails(text):
    assert mask(text) == text


def test_mask_nested_masks_only_strings_and_does_not_mutate():
    rows = [["Ayşe Yılmaz", "ayse@example.com", 42, None, 3.5], ["x", "y", 0, None, 0.0]]
    original = [list(r) for r in rows]
    masked = mask({"rows": rows, "sql": "WHERE x = 'a@b.com'", "n": 1})
    assert masked["rows"][0] == ["Ayşe Yılmaz", MASK, 42, None, 3.5]
    assert masked["sql"] == f"WHERE x = '{MASK}'" and masked["n"] == 1
    assert rows == original


def test_mask_empty():
    assert mask([]) == [] and mask("") == ""


# --------------------------------------------------------------------------- #
# Uçtan uca: e-posta beklenmedik bir sütunda olsa bile maske yakalar
# --------------------------------------------------------------------------- #
def test_email_in_unexpected_column_is_masked(dev_db_path: Path, tmp_path: Path):
    db = tmp_path / "copy.db"
    shutil.copy(dev_db_path, db)
    w = sqlite3.connect(db)
    w.execute(
        "UPDATE products SET description = 'Contact: leak@example.com' WHERE product_id = 1"
    )
    w.commit()
    w.close()

    c = open_readonly(db)
    try:
        r = _q(c, "SELECT description FROM products WHERE product_id = 1")
    finally:
        c.close()
    assert "leak@example.com" in r.rows[0][0]  # bağlantı bu sütunu gizlemez
    assert "@" not in mask(r.rows)[0][0]
