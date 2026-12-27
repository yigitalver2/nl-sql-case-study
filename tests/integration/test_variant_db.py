"""Varyant veritabanı üreticisinin testleri.

Varyant, gizli test setine benzer şekilde aynı şema + farklı veri üretir.
Semantic layer üzerinden yazılan sorgular varyantta da ham tablolar üzerinde
yazılmış golden SQL ile aynı sonucu vermelidir.
"""

import sqlite3

import pytest

from evaluation.compare import compare_rows
from evaluation.golden import GOLDEN_PATH, expected_results, load_golden
from evaluation.make_variant_db import make_variant
from nl2sql.db.connection import open_readonly
from nl2sql.db.semantic_layer import open_database
from tests.conftest import sha256_of
from tests.integration.test_semantic_layer import SAMPLE_SQL

ITEMS = {i.id: i for i in load_golden() + load_golden(GOLDEN_PATH.with_name("golden_holdout.json"))}

VIEW_SQL = {
    **SAMPLE_SQL,
    "G08": "SELECT COUNT(*) FROM v_customers WHERE is_deleted = 0 AND city_norm = 'istanbul'",
    "G26": """SELECT c.city_norm, ROUND(SUM(s.line_revenue), 2) AS t FROM v_sales_lines s
              JOIN v_customers c USING (customer_id) WHERE c.city_norm IS NOT NULL
              GROUP BY c.city_norm ORDER BY t DESC LIMIT 1""",
    "H10": """SELECT ROUND(SUM(s.net_line_revenue), 2) FROM v_sales_lines s
              JOIN v_customers c USING (customer_id) WHERE c.city_norm = 'izmir' AND s.order_year_tr = 2025""",
    "G10": "SELECT ROUND(SUM(net_line_revenue), 2) FROM v_sales_lines WHERE order_year_tr = 2025",
    "G23": """SELECT root_category_name, ROUND(SUM(line_revenue), 2) FROM v_sales_lines
              WHERE order_year_tr = 2025 GROUP BY root_category_name""",
}


@pytest.fixture(scope="module")
def variant_path(dev_db_path, tmp_path_factory):
    out = tmp_path_factory.mktemp("variant") / "variant.db"
    make_variant(dev_db_path, out, seed=7)
    return out


@pytest.fixture(scope="module")
def variant_raw(variant_path):
    conn = open_readonly(variant_path)
    yield conn
    conn.close()


@pytest.fixture(scope="module")
def variant_views(variant_path):
    conn = open_database(variant_path)
    yield conn
    conn.close()


def test_schema_is_unchanged(dev_db_path, variant_path):
    def schema(path):
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return conn.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
        finally:
            conn.close()

    assert schema(dev_db_path) == schema(variant_path)


def test_source_is_untouched(dev_db_path, tmp_path):
    before = sha256_of(dev_db_path)
    make_variant(dev_db_path, tmp_path / "v.db", seed=1)
    assert sha256_of(dev_db_path) == before


def test_refuses_to_overwrite_source(dev_db_path):
    with pytest.raises(ValueError):
        make_variant(dev_db_path, dev_db_path)


def test_refuses_existing_output_without_force(dev_db_path, tmp_path):
    out = tmp_path / "v.db"
    out.write_bytes(b"x")
    with pytest.raises(FileExistsError):
        make_variant(dev_db_path, out)
    make_variant(dev_db_path, out, force=True)
    assert out.read_bytes()[:16] == b"SQLite format 3\x00"


def test_same_seed_is_deterministic(dev_db_path, tmp_path):
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    make_variant(dev_db_path, a, seed=3)
    make_variant(dev_db_path, b, seed=3)
    assert sha256_of(a) == sha256_of(b)


def test_different_seed_differs(dev_db_path, tmp_path):
    a, b = tmp_path / "a.db", tmp_path / "b.db"
    make_variant(dev_db_path, a, seed=3)
    make_variant(dev_db_path, b, seed=4)
    assert sha256_of(a) != sha256_of(b)


def test_sample_answers_change(dev_db_path, variant_raw):
    dev = open_readonly(dev_db_path)
    try:
        changed = [k for k in ("V1", "V2", "V3", "V5", "V6") if
                   expected_results(dev, ITEMS[k])[0] != expected_results(variant_raw, ITEMS[k])[0]]
    finally:
        dev.close()
    assert len(changed) == 5


def test_year_boundary_orders(variant_views):
    rows = dict(variant_views.execute(
        "SELECT order_ts_utc, order_year_tr FROM v_orders "
        "WHERE order_ts_utc IN ('2025-12-31 22:10:00', '2024-12-31 21:30:00')"
    ).fetchall())
    assert rows == {"2025-12-31 22:10:00": 2026, "2024-12-31 21:30:00": 2025}


def test_third_level_category_exists(variant_views):
    depth = variant_views.execute("SELECT MAX(depth) FROM v_category_tree").fetchone()[0]
    assert depth >= 2


@pytest.mark.parametrize("item_id", sorted(k for k, v in ITEMS.items() if v.golden_sql))
def test_all_golden_sql_runs_on_variant(variant_raw, item_id):
    for rows in expected_results(variant_raw, ITEMS[item_id]):
        assert isinstance(rows, list)


@pytest.mark.parametrize("item_id", sorted(VIEW_SQL))
def test_views_match_golden_on_variant(variant_raw, variant_views, item_id):
    expected = expected_results(variant_raw, ITEMS[item_id])[0]
    actual = [list(r) for r in variant_views.execute(VIEW_SQL[item_id]).fetchall()]
    result = compare_rows(expected, actual, ITEMS[item_id].compare)
    assert result.match, (expected, actual, result.reason)
