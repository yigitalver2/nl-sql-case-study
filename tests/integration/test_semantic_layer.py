"""View katmanı testleri: örnek sorular, iş kuralları ve farklı verili DB'ler."""

import pytest

from nl2sql.db.executor import run_query
from nl2sql.db.semantic_layer import (
    ALLOWED_TABLES,
    SEMANTIC_VIEWS,
    VIEW_DOCS,
    open_database,
)
from nl2sql.safety.sql_guard import validate_sql
from tests.helpers import load_sample_questions, make_db


@pytest.fixture
def conn(dev_db_path):
    c = open_database(dev_db_path)
    yield c
    c.close()


def q(conn, sql, max_rows=1000):
    validate_sql(sql, allowed_tables=ALLOWED_TABLES)
    return run_query(conn, sql, max_rows=max_rows, timeout_s=5).rows


def scalar(conn, sql):
    return q(conn, sql)[0][0]


# --------------------------------------------------------------------------- #
# Yapı
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("view", sorted(SEMANTIC_VIEWS))
def test_view_columns_match_docs(conn, view):
    cur = conn.execute(f"SELECT * FROM {view} LIMIT 0")
    assert [d[0] for d in cur.description] == list(VIEW_DOCS[view][1])


def test_every_view_documented():
    assert set(VIEW_DOCS) == set(SEMANTIC_VIEWS)


@pytest.mark.parametrize("view", sorted(SEMANTIC_VIEWS))
def test_views_readable_after_lock(conn, view):
    q(conn, f"SELECT COUNT(*) FROM {view}")


def test_no_view_exposes_email():
    for _, cols in VIEW_DOCS.values():
        assert not any("email" in c for c in cols)


def test_validator_accepts_views():
    validate_sql("SELECT COUNT(*) FROM v_sales_lines", allowed_tables=ALLOWED_TABLES)


# --------------------------------------------------------------------------- #
# Örnek sorular
# --------------------------------------------------------------------------- #
SAMPLE_SQL = {
    "V1": "SELECT COUNT(*) FROM v_products WHERE is_active = 1",
    "V2": "SELECT COUNT(*) FROM v_orders WHERE is_cancelled = 1 AND order_year_tr = 2025",
    "V3": "SELECT ROUND(SUM(line_revenue), 2) FROM v_sales_lines WHERE order_year_tr = 2025",
    "V4": """SELECT COUNT(*) FROM v_customers c WHERE c.is_deleted = 0
             AND NOT EXISTS (SELECT 1 FROM v_orders o WHERE o.customer_id = c.customer_id)""",
    "V5": """SELECT ROUND(SUM(line_revenue), 2) FROM v_sales_lines
             WHERE order_year_tr = 2025 AND category_id IN (
                 SELECT descendant_id FROM v_category_closure
                 WHERE ancestor_id = (SELECT category_id FROM v_category_tree WHERE name = 'Elektronik'))""",
    "V6": """SELECT order_month_tr, ROUND(SUM(line_revenue), 2) FROM v_sales_lines
             WHERE order_year_tr = 2025 GROUP BY order_month_tr ORDER BY order_month_tr""",
}


@pytest.mark.parametrize(
    "item",
    [s for s in load_sample_questions() if "expected_rows" in s],
    ids=lambda s: s["id"],
)
def test_sample_questions_via_views(conn, item):
    rows = q(conn, SAMPLE_SQL[item["id"]])
    assert rows == item["expected_rows"]


# --------------------------------------------------------------------------- #
# İş kuralları (dev DB)
# --------------------------------------------------------------------------- #
def test_order_count_has_no_fanout(conn):
    raw_join = scalar(
        conn,
        "SELECT COUNT(*) FROM orders o JOIN order_items oi USING (order_id) WHERE o.status = 'cancelled'",
    )
    assert scalar(conn, "SELECT COUNT(*) FROM v_orders WHERE is_cancelled = 1") < raw_join


def test_revenue_excludes_cancelled_and_shipping(conn):
    raw = scalar(
        conn,
        """SELECT ROUND(SUM(oi.quantity * oi.unit_price - oi.discount_amount), 2)
           FROM order_items oi JOIN orders o USING (order_id) WHERE o.status <> 'cancelled'""",
    )
    assert scalar(conn, "SELECT ROUND(SUM(line_revenue), 2) FROM v_sales_lines") == raw
    assert scalar(conn, "SELECT COUNT(*) FROM v_sales_lines WHERE status = 'cancelled'") == 0


def test_revenue_includes_pending_and_shipped(conn):
    statuses = {r[0] for r in q(conn, "SELECT DISTINCT status FROM v_sales_lines")}
    assert {"pending", "shipped", "delivered"} <= statuses


def test_net_revenue_equals_revenue_minus_refunds(conn):
    revenue = scalar(conn, "SELECT SUM(line_revenue) FROM v_sales_lines")
    refunds = scalar(
        conn,
        """SELECT SUM(r.refund_amount) FROM returns r
           JOIN order_items oi USING (order_item_id) JOIN orders o USING (order_id)
           WHERE o.status <> 'cancelled'""",
    )
    net = scalar(conn, "SELECT SUM(net_line_revenue) FROM v_sales_lines")
    assert net == pytest.approx(revenue - refunds, abs=0.01)


def test_deleted_customers_orders_in_revenue(conn):
    deleted_rev = scalar(
        conn,
        """SELECT SUM(s.line_revenue) FROM v_sales_lines s
           JOIN v_customers c ON c.customer_id = s.customer_id WHERE c.is_deleted = 1""",
    )
    assert deleted_rev > 0


def test_inactive_products_in_revenue(conn):
    assert scalar(conn, "SELECT COUNT(*) FROM v_sales_lines WHERE product_is_active = 0") > 0


def test_month_uses_turkey_time(conn):
    shifted = scalar(
        conn,
        "SELECT COUNT(*) FROM v_orders WHERE order_month_tr <> strftime('%Y-%m', order_ts_utc)",
    )
    assert shifted > 0


def test_category_closure_includes_self_and_children(conn):
    rows = q(
        conn,
        """SELECT t.name FROM v_category_closure cl JOIN v_category_tree t ON t.category_id = cl.descendant_id
           WHERE cl.ancestor_id = (SELECT category_id FROM v_category_tree WHERE name = 'Elektronik')
           ORDER BY t.name""",
    )
    assert [r[0] for r in rows] == ["Aksesuar", "Bilgisayar", "Elektronik", "Telefon"]


def test_childless_root_category_covers_own_products(conn):
    """Alt kategorisi olmayan ana kategori (Kozmetik) kendi ürünlerini kapsar."""
    direct = scalar(
        conn,
        "SELECT COUNT(*) FROM products WHERE category_id = (SELECT category_id FROM categories WHERE name = 'Kozmetik')",
    )
    via_root = scalar(conn, "SELECT COUNT(*) FROM v_products WHERE root_category_name = 'Kozmetik'")
    assert direct == via_root > 0


def test_city_norm_in_customer_view(conn):
    assert scalar(conn, "SELECT COUNT(*) FROM v_customers WHERE city_norm = 'istanbul'") > scalar(
        conn, "SELECT COUNT(*) FROM v_customers WHERE city = 'İstanbul'"
    )


# --------------------------------------------------------------------------- #
# Farklı verili, elle kurgulanmış DB
# --------------------------------------------------------------------------- #
@pytest.fixture
def crafted(tmp_path):
    path = make_db(
        tmp_path / "crafted.db",
        categories=[
            (1, "Elektronik", None),
            (2, "Aksesuar", 1),
            (3, "Kulaklık", 2),      # 3. seviye
            (4, "Kitap", None),      # alt kategorisi olmayan kök
        ],
        customers=[
            (1, "Ali Veli", "ali@example.com", "ISTANBUL ", "2024-05-01", 0),
            (2, "Ali Veli", "ali2@example.com", "istanbul", "2024-06-01", 0),
            (3, "Ayşe Kaya", "ayse@example.com", None, "2024-07-01", 1),
        ],
        products=[
            (1, "Kablosuz Kulaklık", 3, 1000.0, 1, "d"),
            (2, "Roman", 4, 100.0, 0, "d"),
        ],
        orders=[
            (1, 1, "2025-12-31 22:30:00", "delivered", None, 0.0),   # TR: 2026-01-01
            (2, 2, "2025-12-31 20:00:00", "delivered", None, 49.9),  # TR: 2025-12-31
            (3, 3, "2025-06-30 21:00:00", "Cancelled", None, 0.0),   # büyük harfli status
            (4, 3, "2025-03-10 10:00:00", "shipped", "KOD10", 39.9),
        ],
        order_items=[
            (1, 1, 1, 2, 1000.0, 0.0),
            (2, 2, 2, 1, 100.0, 10.0),
            (3, 3, 1, 5, 1000.0, 0.0),
            (4, 4, 2, 3, 100.0, 30.0),
        ],
        returns=[(1, 1, "2026-01-05", 1, "Vazgeçtim", 1000.0)],
    )
    c = open_database(path)
    yield c
    c.close()


def test_crafted_year_boundary(crafted):
    rows = q(crafted, "SELECT order_id, order_year_tr, order_month_tr FROM v_orders ORDER BY order_id")
    assert rows[0] == [1, 2026, "2026-01"]
    assert rows[1] == [2, 2025, "2025-12"]


def test_crafted_revenue_by_year(crafted):
    rows = q(
        crafted,
        "SELECT order_year_tr, ROUND(SUM(line_revenue), 2) FROM v_sales_lines GROUP BY 1 ORDER BY 1",
    )
    # 2025: sipariş 2 (100-10) + sipariş 4 (300-30); sipariş 3 iptal. 2026: sipariş 1.
    assert rows == [[2025, 360.0], [2026, 2000.0]]


def test_crafted_cancelled_status_case_insensitive(crafted):
    assert scalar(crafted, "SELECT COUNT(*) FROM v_orders WHERE is_cancelled = 1") == 1


def test_crafted_three_level_category(crafted):
    total = scalar(
        crafted,
        """SELECT SUM(line_revenue) FROM v_sales_lines WHERE category_id IN (
               SELECT descendant_id FROM v_category_closure WHERE ancestor_id = 1)""",
    )
    assert total == 2000.0
    path = scalar(crafted, "SELECT path FROM v_category_tree WHERE category_id = 3")
    assert path == "Elektronik > Aksesuar > Kulaklık"
    assert scalar(crafted, "SELECT root_category_name FROM v_products WHERE product_id = 1") == "Elektronik"


def test_crafted_net_revenue(crafted):
    assert scalar(crafted, "SELECT SUM(net_line_revenue) FROM v_sales_lines WHERE order_id = 1") == 1000.0


def test_crafted_city_norm_and_email_hidden(crafted):
    assert scalar(crafted, "SELECT COUNT(*) FROM v_customers WHERE city_norm = 'istanbul'") == 2
    rows = run_query(crafted, "SELECT email FROM customers", max_rows=10, timeout_s=5).rows
    assert all(r[0] is None for r in rows)


def test_category_cycle_does_not_hang(tmp_path):
    path = make_db(tmp_path / "cycle.db", categories=[(1, "A", 2), (2, "B", 1)])
    c = open_database(path)
    try:
        run_query(c, "SELECT COUNT(*) FROM v_category_closure", max_rows=10, timeout_s=2)
        run_query(c, "SELECT COUNT(*) FROM v_category_tree", max_rows=10, timeout_s=2)
    finally:
        c.close()
