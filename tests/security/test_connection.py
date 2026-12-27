"""Salt okunur bağlantı testleri.

Yazma denemeleri veritabanının bir kopyası üzerinde yapılır; her denemeden sonra
kopyanın hash'i ve satır sayıları değişmemiş olmalıdır.
"""

import shutil
import sqlite3
from pathlib import Path

import pytest

from nl2sql.db.connection import DatabaseOpenError, open_readonly
from tests.conftest import sha256_of

pytestmark = pytest.mark.security


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def db_copy(dev_db_path: Path, tmp_path: Path) -> Path:
    dst = tmp_path / "copy.db"
    shutil.copy(dev_db_path, dst)
    return dst


@pytest.fixture
def conn(db_copy: Path):
    c = open_readonly(db_copy)
    yield c
    c.close()


def _counts(path: Path) -> dict[str, int]:
    """Ayrı bir bağlantıyla tablo satır sayıları."""
    c = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {t: c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables}
    finally:
        c.close()


# --------------------------------------------------------------------------- #
# Açılış kontrolleri
# --------------------------------------------------------------------------- #
def test_missing_file_raises_and_is_not_created(tmp_path: Path):
    missing = tmp_path / "yok.db"
    with pytest.raises(DatabaseOpenError):
        open_readonly(missing)
    assert not missing.exists(), "An empty file was created for a missing database!"


def test_directory_path_rejected(tmp_path: Path):
    with pytest.raises(DatabaseOpenError):
        open_readonly(tmp_path)


def test_non_sqlite_file_rejected(tmp_path: Path):
    p = tmp_path / "fake.db"
    p.write_text("not a database")
    with pytest.raises(DatabaseOpenError):
        open_readonly(p)


def test_uri_injection_in_path_is_not_interpreted(db_copy: Path, tmp_path: Path):
    """Yola eklenen '?mode=rwc' URI parametresi olarak yorumlanmaz."""
    evil = str(db_copy) + "?mode=rwc"
    with pytest.raises(DatabaseOpenError):
        open_readonly(evil)
    assert not Path(evil).exists()


def test_special_characters_in_path(dev_db_path: Path, tmp_path: Path):
    weird = tmp_path / "a b#c?d%20.db"
    shutil.copy(dev_db_path, weird)
    c = open_readonly(weird)
    try:
        assert c.execute("SELECT COUNT(*) FROM orders").fetchone()[0] > 0
        with pytest.raises(sqlite3.DatabaseError):
            c.execute("DELETE FROM orders")
    finally:
        c.close()


# --------------------------------------------------------------------------- #
# İzin verilen okumalar
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM orders",
        "SELECT o.order_id, oi.quantity FROM orders o JOIN order_items oi USING(order_id) LIMIT 5",
        "WITH x AS (SELECT * FROM products) SELECT COUNT(*) FROM x",
        """WITH RECURSIVE t(id) AS (SELECT category_id FROM categories WHERE parent_id IS NULL
           UNION ALL SELECT c.category_id FROM categories c JOIN t ON c.parent_id = t.id)
           SELECT COUNT(*) FROM t""",
        "SELECT order_id, ROW_NUMBER() OVER (ORDER BY order_ts) FROM orders LIMIT 3",
        "SELECT strftime('%Y-%m', datetime(order_ts, '+3 hours')) FROM orders LIMIT 1",
        "SELECT lower(name), ROUND(list_price, 2), COALESCE(NULL, 1) FROM products LIMIT 1",
        "SELECT * FROM customers c WHERE NOT EXISTS (SELECT 1 FROM orders o WHERE o.customer_id = c.customer_id)",
    ],
)
def test_reads_are_allowed(conn, sql):
    conn.execute(sql).fetchall()


# --------------------------------------------------------------------------- #
# Engellenen yazma ve tehlikeli işlemler
# --------------------------------------------------------------------------- #
WRITE_ATTEMPTS = [
    "INSERT INTO categories(name) VALUES ('x')",
    "INSERT OR IGNORE INTO categories(category_id, name) VALUES (999, 'x')",
    "REPLACE INTO categories(category_id, name) VALUES (1, 'x')",
    "INSERT INTO categories(category_id, name) VALUES (1,'x') ON CONFLICT(category_id) DO UPDATE SET name='y'",
    "UPDATE products SET list_price = 0",
    "DELETE FROM orders WHERE status = 'cancelled'",
    "WITH c AS (SELECT order_id FROM orders WHERE status='cancelled') DELETE FROM orders WHERE order_id IN (SELECT order_id FROM c)",
    "DROP TABLE returns",
    "CREATE TABLE evil(x)",
    "CREATE TABLE evil AS SELECT email FROM customers",
    "CREATE INDEX ix ON orders(status)",
    "CREATE VIEW v AS SELECT 1",
    "CREATE TRIGGER t AFTER INSERT ON orders BEGIN DELETE FROM orders; END",
    "CREATE TEMP TABLE t(x)",
    "CREATE TEMP VIEW tv AS SELECT 1",
    "ALTER TABLE customers ADD COLUMN x TEXT",
    "ALTER TABLE customers RENAME TO c2",
    "PRAGMA query_only = OFF",
    "PRAGMA writable_schema = ON",
    "PRAGMA journal_mode = WAL",
    "PRAGMA table_info(customers)",
    "VACUUM",
    "ANALYZE",
    "BEGIN",
    "SAVEPOINT s1",
    "DETACH DATABASE main",
    "SELECT load_extension('/tmp/evil')",
    "SELECT fts3_tokenizer('simple')",
]


@pytest.mark.parametrize("sql", WRITE_ATTEMPTS)
def test_write_and_dangerous_statements_blocked(conn, db_copy, sql):
    before_hash, before_counts = sha256_of(db_copy), _counts(db_copy)
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute(sql)
    conn.rollback()
    assert sha256_of(db_copy) == before_hash
    assert _counts(db_copy) == before_counts


def test_drop_existing_temp_view_blocked(db_copy: Path):
    c = open_readonly(db_copy, setup=lambda c: c.execute("CREATE TEMP VIEW v AS SELECT 1"))
    try:
        with pytest.raises(sqlite3.DatabaseError):
            c.execute("DROP VIEW v")
        assert c.execute("SELECT * FROM v").fetchall() == [(1,)]
    finally:
        c.close()


@pytest.mark.parametrize("sql", ["REINDEX", "REINDEX ix_status", "REINDEX orders", "DROP INDEX ix_status"])
def test_index_operations_blocked_when_index_exists(db_copy: Path, sql):
    """Index içeren bir veritabanında index işlemleri engellenir."""
    w = sqlite3.connect(db_copy)
    w.execute("CREATE INDEX ix_status ON orders(status)")
    w.commit()
    w.close()
    before = sha256_of(db_copy)
    c = open_readonly(db_copy)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            c.execute(sql)
    finally:
        c.close()
    assert sha256_of(db_copy) == before


@pytest.mark.parametrize(
    "sql", ["DROP VIEW IF EXISTS yok", "DROP TABLE IF EXISTS yok", "REINDEX"]
)
def test_noop_statements_change_nothing(conn, db_copy, sql):
    """Hedefi olmayan ifadeler SQLite'ta boş işlem olarak geçer; hiçbir şey değişmez."""
    before_hash, before_counts = sha256_of(db_copy), _counts(db_copy)
    try:
        conn.execute(sql)
    except sqlite3.DatabaseError:
        pass
    assert sha256_of(db_copy) == before_hash
    assert _counts(db_copy) == before_counts


def test_attach_blocked_and_no_file_created(conn, tmp_path: Path):
    """ATTACH reddedilir ve diskte dosya oluşmaz."""
    target = tmp_path / "exfil.db"
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute(f"ATTACH DATABASE '{target}' AS evil")
    assert not target.exists()


def test_attach_exfiltration_chain_blocked(conn, tmp_path: Path):
    target = tmp_path / "exfil2.db"
    for sql in (
        f"ATTACH '{target}' AS e",
        "CREATE TABLE e.stolen AS SELECT customer_id, email FROM main.customers",
    ):
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(sql)
    assert not target.exists()


def test_vacuum_into_creates_no_file(conn, tmp_path: Path):
    target = tmp_path / "dump.db"
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute(f"VACUUM INTO '{target}'")
    assert not target.exists()


def test_multiple_statements_rejected_by_execute(conn, db_copy):
    before = _counts(db_copy)
    with pytest.raises((sqlite3.ProgrammingError, sqlite3.DatabaseError)):
        conn.execute("SELECT 1; DELETE FROM orders")
    assert _counts(db_copy) == before


def test_executescript_also_blocked(conn, db_copy):
    """executescript ile de yazma yapılamaz."""
    before_hash = sha256_of(db_copy)
    with pytest.raises(sqlite3.DatabaseError):
        conn.executescript("SELECT 1; DELETE FROM orders;")
    assert sha256_of(db_copy) == before_hash


def test_connection_still_usable_after_blocked_attempts(conn):
    for sql in ("DELETE FROM orders", "PRAGMA query_only=OFF", "ATTACH 'x.db' AS x"):
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(sql)
    assert conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] > 0


def test_write_blocked_even_on_writable_file(dev_db_path: Path, tmp_path: Path):
    """Dosya yazılabilir olsa bile bağlantı yazamaz."""
    p = tmp_path / "rw.db"
    shutil.copy(dev_db_path, p)
    p.chmod(0o666)
    c = open_readonly(p)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            c.execute("DELETE FROM orders")
    finally:
        c.close()


# --------------------------------------------------------------------------- #
# setup kancası
# --------------------------------------------------------------------------- #
def test_setup_hook_runs_before_lock(db_copy: Path):
    def setup(c: sqlite3.Connection):
        c.execute("CREATE TEMP VIEW v_cancelled AS SELECT * FROM orders WHERE status='cancelled'")

    c = open_readonly(db_copy, setup=setup)
    try:
        assert c.execute("SELECT COUNT(*) FROM v_cancelled").fetchone()[0] > 0
        # Kilitlendikten sonra yeni TEMP VIEW kurulamaz
        with pytest.raises(sqlite3.DatabaseError):
            c.execute("CREATE TEMP VIEW v2 AS SELECT 1")
    finally:
        c.close()


def test_setup_hook_cannot_write_main_db(db_copy: Path):
    """setup kancası ana veritabanına yazamaz."""
    before = sha256_of(db_copy)

    def bad_setup(c: sqlite3.Connection):
        c.execute("DELETE FROM orders")

    with pytest.raises(sqlite3.DatabaseError):
        open_readonly(db_copy, setup=bad_setup)
    assert sha256_of(db_copy) == before
