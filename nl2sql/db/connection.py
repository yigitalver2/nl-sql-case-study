"""Salt okunur SQLite bağlantısı.

Bağlantı dört katmanla kilitlenir:
  1. `mode=ro` URI          → dosya salt okunur açılır; dosya yoksa oluşturulmaz.
  2. SQLITE_LIMIT_ATTACHED=0 → ATTACH ile başka bir dosyaya bağlanılamaz.
  3. PRAGMA query_only=ON    → TEMP nesneler dahil hiçbir yazma yapılamaz.
  4. Authorizer              → SQLite her işlemi derlerken sorar; yalnızca okuma
                               işlemlerine izin verilir. Gizli sütunlar
                               (varsayılan: customers.email) okunduğunda değer
                               NULL döner; WHERE gibi koşullarda da NULL'dır.

`setup` kancası kilitlerden önce çalışır (ör. TEMP VIEW oluşturma), çünkü
kilitlendikten sonra TEMP nesne oluşturulamaz. PRAGMA query_only, authorizer
PRAGMA'yı reddettiği için ondan önce çalıştırılır.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Callable

SQLITE_HEADER = b"SQLite format 3\x00"

# Authorizer'ın izin verdiği işlemler; geri kalan her şey reddedilir.
_ALLOWED_ACTIONS = frozenset(
    {
        sqlite3.SQLITE_SELECT,
        sqlite3.SQLITE_READ,
        sqlite3.SQLITE_FUNCTION,
        sqlite3.SQLITE_RECURSIVE,
    }
)

# Okuma bağlamında da izin verilmeyen fonksiyonlar.
_BLOCKED_FUNCTIONS = frozenset(
    {"load_extension", "fts3_tokenizer", "readfile", "writefile", "edit"}
)


# Okunduğunda NULL dönecek (tablo, sütun) çiftleri.
DEFAULT_HIDDEN_COLUMNS = frozenset({("customers", "email")})


class DatabaseOpenError(Exception):
    """Database file is missing, is a directory, or is not SQLite."""


def _make_authorizer(hidden_columns: frozenset[tuple[str, str]]):
    hidden = {(t.lower(), c.lower()) for t, c in hidden_columns}

    def _authorizer(action: int, arg1, arg2, _db_name, _trigger) -> int:
        if action not in _ALLOWED_ACTIONS:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in _BLOCKED_FUNCTIONS:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_READ and ((arg1 or "").lower(), (arg2 or "").lower()) in hidden:
            return sqlite3.SQLITE_IGNORE  # sütun değeri NULL olarak okunur
        return sqlite3.SQLITE_OK

    return _authorizer


def _validate_path(db_path: str | Path) -> Path:
    path = Path(db_path).expanduser()
    if not path.exists():
        raise DatabaseOpenError(f"Database file not found: {path}")
    if not path.is_file():
        raise DatabaseOpenError(f"Database path is not a file: {path}")
    with path.open("rb") as f:
        if f.read(len(SQLITE_HEADER)) != SQLITE_HEADER:
            raise DatabaseOpenError(f"File is not a SQLite database: {path}")
    return path.resolve()


def open_readonly(
    db_path: str | Path,
    setup: Callable[[sqlite3.Connection], None] | None = None,
    hidden_columns: frozenset[tuple[str, str]] = DEFAULT_HIDDEN_COLUMNS,
) -> sqlite3.Connection:
    """DB'yi salt okunur açar, varsa `setup` kancasını çalıştırır ve kilitler."""
    path = _validate_path(db_path)

    # as_uri() yoldaki '?', '#', boşluk gibi karakterleri kodlar; böylece
    # dosya adı URI parametresi olarak yorumlanamaz.
    uri = f"{path.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)

    try:
        if setup is not None:
            setup(conn)
        conn.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        conn.execute("PRAGMA query_only = ON")
        conn.set_authorizer(_make_authorizer(hidden_columns))
    except Exception:
        conn.close()
        raise
    return conn
