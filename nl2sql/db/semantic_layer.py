"""İş kurallarını içeren TEMP VIEW'lar.

Bağlantı kilitlenmeden önce oluşturulur ve yalnızca o bağlantıda yaşar;
veritabanı dosyası değişmez.

Kurallar:
  - Tarihler Türkiye saatine (UTC+3) çevrilir: *_tr sütunları.
  - Ciro = quantity * unit_price - discount_amount; iptal edilmemiş siparişler;
    kargo ücreti dahil değil.
  - Net ciro = ciro - refund_amount (iade, siparişin dönemine yazılır).
  - Müşteri görünümünde e-posta yoktur; şehir normalize edilmiş haliyle de verilir.
  - Kategori ağacı her derinlikte çalışır (recursive).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from nl2sql.db.connection import open_readonly
from nl2sql.db.text_functions import register_text_functions
from nl2sql.safety.sql_guard import BASE_TABLES

TZ_OFFSET = "+3 hours"
MAX_CATEGORY_DEPTH = 20  # döngüsel parent_id'ye karşı üst sınır

_VIEWS_SQL: dict[str, str] = {
    "v_category_tree": f"""
        WITH RECURSIVE tree(category_id, name, parent_id, root_category_id,
                            root_category_name, depth, path) AS (
            SELECT category_id, name, parent_id, category_id, name, 0, name
            FROM main.categories WHERE parent_id IS NULL
            UNION ALL
            SELECT c.category_id, c.name, c.parent_id, t.root_category_id,
                   t.root_category_name, t.depth + 1, t.path || ' > ' || c.name
            FROM main.categories c JOIN tree t ON c.parent_id = t.category_id
            WHERE t.depth < {MAX_CATEGORY_DEPTH}
        )
        SELECT category_id, name, parent_id, root_category_id, root_category_name, depth, path
        FROM tree
    """,
    "v_category_closure": f"""
        WITH RECURSIVE closure(ancestor_id, descendant_id, depth) AS (
            SELECT category_id, category_id, 0 FROM main.categories
            UNION ALL
            SELECT cl.ancestor_id, c.category_id, cl.depth + 1
            FROM closure cl JOIN main.categories c ON c.parent_id = cl.descendant_id
            WHERE cl.depth < {MAX_CATEGORY_DEPTH}
        )
        SELECT ancestor_id, descendant_id, depth FROM closure
    """,
    "v_orders": f"""
        SELECT o.order_id,
               o.customer_id,
               o.status,
               CASE WHEN lower(trim(o.status)) = 'cancelled' THEN 1 ELSE 0 END AS is_cancelled,
               o.coupon_code,
               o.shipping_fee,
               o.order_ts AS order_ts_utc,
               datetime(o.order_ts, '{TZ_OFFSET}') AS order_ts_tr,
               date(o.order_ts, '{TZ_OFFSET}') AS order_date_tr,
               strftime('%Y-%m', o.order_ts, '{TZ_OFFSET}') AS order_month_tr,
               CAST(strftime('%Y', o.order_ts, '{TZ_OFFSET}') AS INTEGER) AS order_year_tr,
               CAST(strftime('%m', o.order_ts, '{TZ_OFFSET}') AS INTEGER) AS order_month_num_tr
        FROM main.orders o
    """,
    "v_customers": """
        SELECT customer_id, full_name, city, norm_tr(city) AS city_norm, signup_date, is_deleted
        FROM main.customers
    """,
    "v_products": """
        SELECT p.product_id, p.name, p.category_id, t.name AS category_name,
               t.root_category_id, t.root_category_name, p.list_price, p.is_active
        FROM main.products p
        LEFT JOIN v_category_tree t ON t.category_id = p.category_id
    """,
    "v_sales_lines": """
        SELECT oi.order_item_id,
               oi.order_id,
               o.customer_id,
               oi.product_id,
               p.name AS product_name,
               p.is_active AS product_is_active,
               p.category_id,
               t.name AS category_name,
               t.root_category_id,
               t.root_category_name,
               oi.quantity,
               oi.unit_price,
               oi.discount_amount,
               oi.quantity * oi.unit_price - oi.discount_amount AS line_revenue,
               COALESCE(r.refund_amount, 0) AS refund_amount,
               COALESCE(r.returned_quantity, 0) AS returned_quantity,
               oi.quantity * oi.unit_price - oi.discount_amount
                   - COALESCE(r.refund_amount, 0) AS net_line_revenue,
               o.status,
               o.coupon_code,
               o.order_ts_tr,
               o.order_date_tr,
               o.order_month_tr,
               o.order_year_tr,
               o.order_month_num_tr
        FROM main.order_items oi
        JOIN v_orders o ON o.order_id = oi.order_id
        LEFT JOIN main.products p ON p.product_id = oi.product_id
        LEFT JOIN v_category_tree t ON t.category_id = p.category_id
        LEFT JOIN (
            SELECT order_item_id, SUM(refund_amount) AS refund_amount,
                   SUM(quantity) AS returned_quantity
            FROM main.returns GROUP BY order_item_id
        ) r ON r.order_item_id = oi.order_item_id
        WHERE o.is_cancelled = 0
    """,
    "v_returns": """
        SELECT r.return_id,
               r.order_item_id,
               oi.order_id,
               o.customer_id,
               oi.product_id,
               p.name AS product_name,
               p.category_id,
               t.name AS category_name,
               t.root_category_id,
               t.root_category_name,
               r.return_date,
               strftime('%Y-%m', r.return_date) AS return_month,
               CAST(strftime('%Y', r.return_date) AS INTEGER) AS return_year,
               r.quantity AS returned_quantity,
               r.reason,
               r.refund_amount,
               o.status AS order_status,
               o.order_date_tr,
               o.order_month_tr,
               o.order_year_tr
        FROM main.returns r
        LEFT JOIN main.order_items oi ON oi.order_item_id = r.order_item_id
        LEFT JOIN v_orders o ON o.order_id = oi.order_id
        LEFT JOIN main.products p ON p.product_id = oi.product_id
        LEFT JOIN v_category_tree t ON t.category_id = p.category_id
    """,
}

VIEW_DOCS: dict[str, tuple[str, dict[str, str]]] = {
    "v_orders": (
        "One row per order (all statuses). Dates converted to Turkey time (UTC+3).",
        {
            "order_id": "order id",
            "customer_id": "customer id",
            "status": "pending | shipped | delivered | cancelled",
            "is_cancelled": "1 if the order is cancelled, else 0",
            "coupon_code": "coupon code or NULL",
            "shipping_fee": "shipping fee (TL), not part of revenue",
            "order_ts_utc": "original timestamp (UTC)",
            "order_ts_tr": "timestamp in Turkey time",
            "order_date_tr": "date in Turkey time (YYYY-MM-DD)",
            "order_month_tr": "month in Turkey time (YYYY-MM)",
            "order_year_tr": "year in Turkey time (integer)",
            "order_month_num_tr": "month number 1-12 in Turkey time (integer)",
        },
    ),
    "v_sales_lines": (
        "One row per order line of NON-cancelled orders. Use for revenue (ciro): "
        "SUM(line_revenue). Net revenue: SUM(net_line_revenue). Shipping excluded.",
        {
            "order_item_id": "order line id",
            "order_id": "order id",
            "customer_id": "customer id (includes deleted customers)",
            "product_id": "product id",
            "product_name": "product name",
            "product_is_active": "1 if the product is currently on sale",
            "category_id": "leaf category id of the product",
            "category_name": "leaf category name",
            "root_category_id": "top-level category id",
            "root_category_name": "top-level category name",
            "quantity": "units sold",
            "unit_price": "unit price at time of sale (TL)",
            "discount_amount": "total discount on the line (TL)",
            "line_revenue": "quantity * unit_price - discount_amount (TL)",
            "refund_amount": "total refunded for this line (TL), 0 if none",
            "returned_quantity": "units returned for this line, 0 if none",
            "net_line_revenue": "line_revenue - refund_amount (TL)",
            "status": "order status (never cancelled here)",
            "coupon_code": "coupon code of the order or NULL",
            "order_ts_tr": "order timestamp in Turkey time",
            "order_date_tr": "order date in Turkey time",
            "order_month_tr": "order month in Turkey time (YYYY-MM)",
            "order_year_tr": "order year in Turkey time (integer)",
            "order_month_num_tr": "order month number in Turkey time (integer)",
        },
    ),
    "v_customers": (
        "One row per customer. Email is not available. Exclude is_deleted = 1 when counting customers.",
        {
            "customer_id": "customer id",
            "full_name": "full name (not unique; group by customer_id)",
            "city": "city as entered (inconsistent spelling)",
            "city_norm": "normalized city: lowercase ASCII, e.g. 'istanbul', 'izmir'",
            "signup_date": "signup date (YYYY-MM-DD)",
            "is_deleted": "1 if the customer deleted their account",
        },
    ),
    "v_products": (
        "One row per product with its category. Products on sale: is_active = 1.",
        {
            "product_id": "product id",
            "name": "product name",
            "category_id": "leaf category id",
            "category_name": "leaf category name",
            "root_category_id": "top-level category id",
            "root_category_name": "top-level category name",
            "list_price": "current list price (TL)",
            "is_active": "1 if currently on sale",
        },
    ),
    "v_returns": (
        "One row per return. return_date is a local date.",
        {
            "return_id": "return id",
            "order_item_id": "returned order line id",
            "order_id": "order id",
            "customer_id": "customer id",
            "product_id": "product id",
            "product_name": "product name",
            "category_id": "leaf category id",
            "category_name": "leaf category name",
            "root_category_id": "top-level category id",
            "root_category_name": "top-level category name",
            "return_date": "return date (YYYY-MM-DD)",
            "return_month": "return month (YYYY-MM)",
            "return_year": "return year (integer)",
            "returned_quantity": "units returned",
            "reason": "return reason",
            "refund_amount": "refunded amount (TL)",
            "order_status": "status of the original order",
            "order_date_tr": "original order date in Turkey time",
            "order_month_tr": "original order month in Turkey time (YYYY-MM)",
            "order_year_tr": "original order year in Turkey time (integer)",
        },
    ),
    "v_category_tree": (
        "One row per category with its top-level ancestor and full path.",
        {
            "category_id": "category id",
            "name": "category name",
            "parent_id": "parent category id, NULL for top-level",
            "root_category_id": "top-level ancestor id (itself if top-level)",
            "root_category_name": "top-level ancestor name",
            "depth": "0 for top-level",
            "path": "e.g. 'Elektronik > Telefon'",
        },
    ),
    "v_category_closure": (
        "All (ancestor, descendant) category pairs including self-pairs. "
        "Category X including subcategories: category_id IN "
        "(SELECT descendant_id FROM v_category_closure WHERE ancestor_id = X).",
        {
            "ancestor_id": "ancestor category id",
            "descendant_id": "descendant category id (equals ancestor_id at depth 0)",
            "depth": "distance between the two",
        },
    ),
}

SEMANTIC_VIEWS = frozenset(_VIEWS_SQL)
ALLOWED_TABLES = BASE_TABLES | SEMANTIC_VIEWS


def install_semantic_layer(conn: sqlite3.Connection) -> None:
    register_text_functions(conn)
    for name, body in _VIEWS_SQL.items():
        conn.execute(f"CREATE TEMP VIEW {name} AS {body}")


def open_database(db_path: str | Path) -> sqlite3.Connection:
    """Salt okunur bağlantı açar ve view'ları kurar."""
    return open_readonly(db_path, setup=install_semantic_layer)
