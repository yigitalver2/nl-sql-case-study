"""Süre ve satır limitli sorgu çalıştırıcı.

- Süre limiti: SQLite progress handler'ı her N adımda bir çağrılır; süre
  dolduysa sorgu "interrupted" hatasıyla kesilir.
- Satır limiti: en fazla `max_rows + 1` satır çekilir; fazlası varsa sonuç
  kesilir ve `truncated=True` döner. Sonucun tamamı belleğe alınmaz.

Sorgular yalnızca `execute` ile çalışır (tek ifade). SQLite hataları
`QueryError` olarak, orijinal mesajı korunarak sarılır.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass

# Progress handler'ın kaç VM adımında bir çağrılacağı.
_PROGRESS_EVERY_N_OPS = 1000


class QueryError(Exception):
    """The query was rejected by SQLite or failed."""


class QueryTimeoutError(QueryError):
    """The query exceeded the time limit and was interrupted."""


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list]
    truncated: bool
    elapsed_s: float


def run_query(
    conn: sqlite3.Connection,
    sql: str,
    *,
    max_rows: int,
    timeout_s: float,
) -> QueryResult:
    if max_rows < 1:
        raise ValueError("max_rows must be at least 1")
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")

    start = time.monotonic()
    deadline = start + timeout_s
    timed_out = False

    def _progress() -> int:
        nonlocal timed_out
        if time.monotonic() > deadline:
            timed_out = True
            return 1  # sıfırdan farklı dönüş sorguyu keser
        return 0

    conn.set_progress_handler(_progress, _PROGRESS_EVERY_N_OPS)
    cur = None
    try:
        cur = conn.execute(sql)
        columns = [d[0] for d in cur.description] if cur.description else []
        fetched = cur.fetchmany(max_rows + 1) if cur.description else []
    except sqlite3.Error as e:
        if timed_out:
            raise QueryTimeoutError(
                f"Query exceeded the {timeout_s:g}s time limit and was interrupted."
            ) from e
        raise QueryError(str(e)) from e
    finally:
        # Limit yalnızca bu sorgu için geçerli; bağlantıda bırakılmaz.
        if cur is not None:
            cur.close()
        conn.set_progress_handler(None, 0)

    truncated = len(fetched) > max_rows
    rows = [list(r) for r in fetched[:max_rows]]
    return QueryResult(
        columns=columns,
        rows=rows,
        truncated=truncated,
        elapsed_s=time.monotonic() - start,
    )
