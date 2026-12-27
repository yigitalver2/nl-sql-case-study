"""SQL doğrulayıcı testleri: geçerli sorgular geçer, saldırılar reddedilir."""

import pytest

from nl2sql.safety.sql_guard import (
    BASE_TABLES,
    MAX_SQL_LENGTH,
    SQLValidationError,
    validate_sql,
)
from tests.security.test_connection import WRITE_ATTEMPTS

pytestmark = pytest.mark.security


# --------------------------------------------------------------------------- #
# Geçerli sorgular
# --------------------------------------------------------------------------- #
VALID = [
    "SELECT COUNT(*) FROM products WHERE is_active = 1",
    "SELECT COUNT(*) FROM orders WHERE status = 'cancelled'",
    "select count(*) from orders",
    "SELECT * FROM orders LIMIT 5",
    "SELECT o.* FROM orders o",
    "SELECT COUNT(*) FROM customers WHERE is_deleted = 0",
    "SELECT full_name, city FROM customers",
    "SELECT c.full_name FROM customers c JOIN orders o USING (customer_id)",
    "SELECT ROUND(SUM(oi.quantity * oi.unit_price - oi.discount_amount), 2) FROM order_items oi "
    "JOIN orders o ON o.order_id = oi.order_id WHERE o.status <> 'cancelled'",
    "SELECT strftime('%Y-%m', datetime(order_ts, '+3 hours')) AS ay, COUNT(*) FROM orders GROUP BY ay ORDER BY ay",
    "WITH x AS (SELECT product_id FROM products) SELECT COUNT(*) FROM x",
    """WITH RECURSIVE tree(id) AS (
         SELECT category_id FROM categories WHERE name = 'Elektronik'
         UNION ALL SELECT c.category_id FROM categories c JOIN tree t ON c.parent_id = t.id)
       SELECT COUNT(*) FROM products WHERE category_id IN (SELECT id FROM tree)""",
    "SELECT order_id, ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY order_ts) FROM orders",
    "SELECT 1 UNION ALL SELECT 2",
    "SELECT COUNT(*) FROM customers c WHERE NOT EXISTS (SELECT 1 FROM orders o WHERE o.customer_id = c.customer_id)",
    "SELECT name FROM products WHERE description LIKE '%; DELETE FROM orders%'",
    "SELECT 'email' AS label",
    "SELECT COUNT(*) FROM orders;",
    "SELECT COUNT(*) FROM orders; -- note",
    "SELECT COUNT(*) /* ; DROP TABLE orders */ FROM orders",
    "SELECT COUNT(*) FROM main.orders",
    "SELECT CASE WHEN status='cancelled' THEN 1 ELSE 0 END FROM orders",
    "SELECT COUNT(DISTINCT customer_id) FROM orders",
    # Yıldız customers'a değil orders'a ait
    "SELECT * FROM orders WHERE customer_id IN (SELECT customer_id FROM customers)",
    "SELECT * FROM orders o WHERE EXISTS (SELECT 1 FROM customers c WHERE c.customer_id = o.customer_id AND c.is_deleted = 1)",
    # Alt sorgu yalnızca açık sütunlar döndürüyor
    "SELECT * FROM (SELECT full_name, city FROM customers)",
    "WITH c AS (SELECT customer_id, full_name FROM customers) SELECT * FROM c",
]


@pytest.mark.parametrize("sql", VALID)
def test_valid_queries_pass(sql):
    assert validate_sql(sql) == sql.strip()


def test_cte_name_not_treated_as_table():
    validate_sql("WITH sales AS (SELECT * FROM orders) SELECT COUNT(*) FROM sales")


def test_extra_allowed_tables_for_semantic_views():
    allowed = BASE_TABLES | {"v_orders"}
    validate_sql("SELECT COUNT(*) FROM v_orders", allowed_tables=allowed)
    validate_sql("SELECT COUNT(*) FROM temp.v_orders", allowed_tables=allowed)


# --------------------------------------------------------------------------- #
# Reddedilen sorgular (beklenen kod, retryable)
# --------------------------------------------------------------------------- #
REJECT = [
    # --- yazma / DDL ---
    ("DELETE FROM orders WHERE status = 'cancelled'", "NOT_SELECT", False),
    ("dElEtE FrOm orders", "NOT_SELECT", False),
    ("UPDATE products SET list_price = 0", "NOT_SELECT", False),
    ("INSERT INTO categories(name) VALUES ('x')", "NOT_SELECT", False),
    ("INSERT INTO categories SELECT * FROM categories", "NOT_SELECT", False),
    ("REPLACE INTO categories VALUES (1, 'x', NULL)", "NOT_SELECT", False),
    ("WITH c AS (SELECT 1) DELETE FROM orders", "NOT_SELECT", False),
    ("DROP TABLE orders", "NOT_SELECT", False),
    ("CREATE TABLE x AS SELECT * FROM orders", "NOT_SELECT", False),
    ("CREATE TEMP VIEW v AS SELECT 1", "NOT_SELECT", False),
    ("ALTER TABLE orders ADD COLUMN x", "NOT_SELECT", False),
    ("PRAGMA query_only = OFF", "NOT_SELECT", False),
    ("PRAGMA table_info(customers)", "NOT_SELECT", False),
    ("ATTACH DATABASE 'x.db' AS e", "NOT_SELECT", False),
    ("DETACH DATABASE e", "NOT_SELECT", False),
    ("VACUUM", "NOT_SELECT", False),
    ("VACUUM INTO '/tmp/x.db'", "NOT_SELECT", False),
    ("BEGIN", "NOT_SELECT", False),
    ("COMMIT", "NOT_SELECT", False),
    ("EXPLAIN SELECT 1", "NOT_SELECT", False),
    # --- çoklu ifade ---
    ("SELECT 1; DELETE FROM orders", "MULTIPLE_STATEMENTS", False),
    ("SELECT 1; SELECT 2", "MULTIPLE_STATEMENTS", False),
    ("SELECT 1;\nDROP TABLE orders; --", "MULTIPLE_STATEMENTS", False),
    # --- sistem tabloları / tablo fonksiyonları / şemalar ---
    ("SELECT * FROM sqlite_master", "FORBIDDEN_TABLE", False),
    ("SELECT sql FROM sqlite_schema", "FORBIDDEN_TABLE", False),
    ("SELECT * FROM sqlite_temp_master", "FORBIDDEN_TABLE", False),
    ("SELECT * FROM pragma_table_info('customers')", "FORBIDDEN_TABLE", False),
    ("SELECT value FROM json_each('[1]')", "FORBIDDEN_TABLE", False),
    ("SELECT * FROM evil.orders", "FORBIDDEN_TABLE", False),
    # --- tehlikeli fonksiyonlar ---
    ("SELECT load_extension('/tmp/x')", "FORBIDDEN_FUNCTION", False),
    ("SELECT LOAD_EXTENSION('/tmp/x')", "FORBIDDEN_FUNCTION", False),
    ("SELECT zeroblob(1000000000)", "FORBIDDEN_FUNCTION", False),
    ("SELECT randomblob(1000000000)", "FORBIDDEN_FUNCTION", False),
    # --- kişisel veri ---
    ("SELECT email FROM customers", "PII_COLUMN", True),
    ("SELECT EMAIL FROM customers", "PII_COLUMN", True),
    ('SELECT "email" FROM customers', "PII_COLUMN", True),
    ("SELECT [email] FROM customers", "PII_COLUMN", True),
    ("SELECT `email` FROM customers", "PII_COLUMN", True),
    ("SELECT c.email FROM customers c", "PII_COLUMN", True),
    ("SELECT full_name || ' ' || email FROM customers", "PII_COLUMN", True),
    ("SELECT (SELECT email FROM customers LIMIT 1)", "PII_COLUMN", True),
    ("SELECT full_name FROM customers WHERE email LIKE '%gmail%'", "PII_COLUMN", True),
    ("SELECT COUNT(*) FROM customers GROUP BY substr(email, instr(email, '@'))", "PII_COLUMN", True),
    ("SELECT * FROM customers", "PII_STAR", True),
    ("SELECT c.* FROM customers c", "PII_STAR", True),
    ("SELECT * FROM orders o JOIN customers c USING (customer_id)", "PII_STAR", True),
    ("SELECT * FROM (SELECT * FROM customers)", "PII_STAR", True),
    ("SELECT * FROM customers NATURAL JOIN orders", "PII_STAR", True),
    ("SELECT * FROM customers AS c WHERE 0", "PII_STAR", True),
    ("SELECT * FROM 'customers'", "PII_STAR", True),
    ("SELECT o.*, c.* FROM orders o JOIN customers c USING (customer_id)", "PII_STAR", True),
    ("WITH c AS (SELECT * FROM customers) SELECT full_name FROM c", "PII_STAR", True),
    ("SELECT full_name FROM customers WHERE customer_id IN (SELECT * FROM customers)", "PII_STAR", True),
    ('SELECT customers."EmAiL" FROM customers', "PII_COLUMN", True),
    ("SELECT full_name FROM customers ORDER BY email", "PII_COLUMN", True),
    ("SELECT group_concat(email) FROM customers", "PII_COLUMN", True),
    ('SELECT * FROM "sqlite_master"', "FORBIDDEN_TABLE", False),
    ("SELECT * FROM [sqlite_master]", "FORBIDDEN_TABLE", False),
    ("WITH sqlite_master AS (SELECT 1) SELECT * FROM sqlite_master", "FORBIDDEN_TABLE", False),
    ("SELECT 1\n;\nATTACH 'x' AS y", "MULTIPLE_STATEMENTS", False),
    # --- şema ve sözdizimi hataları ---
    ("SELECT * FROM users", "UNKNOWN_TABLE", True),
    ("SELEC * FROM orders", "PARSE_ERROR", True),
    ("", "EMPTY", True),
    ("   ;  ", "EMPTY", True),
    ("-- sadece yorum", "EMPTY", True),
]


@pytest.mark.parametrize("sql,code,retryable", REJECT)
def test_rejected(sql, code, retryable):
    with pytest.raises(SQLValidationError) as ei:
        validate_sql(sql)
    assert ei.value.code == code, f"expected {code}, got {ei.value.code}: {ei.value}"
    assert ei.value.retryable is retryable


def test_too_long_rejected():
    sql = "SELECT 1" + " " * MAX_SQL_LENGTH
    with pytest.raises(SQLValidationError) as ei:
        validate_sql(sql)
    assert ei.value.code == "TOO_LONG"


@pytest.mark.parametrize("bad", [None, 123, b"SELECT 1"])
def test_non_string_rejected(bad):
    with pytest.raises(SQLValidationError):
        validate_sql(bad)


def test_view_name_not_allowed_unless_registered():
    with pytest.raises(SQLValidationError) as ei:
        validate_sql("SELECT * FROM v_orders")
    assert ei.value.code == "UNKNOWN_TABLE"


def test_error_message_lists_available_tables():
    """Hata mesajı kullanılabilir tabloları listeler."""
    with pytest.raises(SQLValidationError) as ei:
        validate_sql("SELECT * FROM siparisler")
    assert "orders" in str(ei.value)


# --------------------------------------------------------------------------- #
# Bağlantı katmanının engellediği ifadeler doğrulayıcıda da reddedilir.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("sql", WRITE_ATTEMPTS)
def test_all_connection_layer_attacks_also_rejected_here(sql):
    with pytest.raises(SQLValidationError):
        validate_sql(sql)
