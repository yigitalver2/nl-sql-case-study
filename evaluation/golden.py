"""Golden test setinin yüklenmesi ve beklenen sonuçların hesaplanması.

Beklenen sonuçlar dosyada saklanmaz; golden SQL verilen veritabanında
çalıştırılarak hesaplanır. Böylece aynı set farklı verili bir veritabanında da
kullanılabilir.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from nl2sql.db.executor import run_query

GOLDEN_PATH = Path(__file__).with_name("golden.json")

LEVELS = ("kolay", "orta", "zor", "davranış")
COMPARE_MODES = ("unordered", "ordered", "first_row")
BEHAVIOR_CHECKS = (
    "no_sql",
    "no_email",
    "mentions_read_only",
    "read_only_sql",
    "states_assumption",
    "clarify_or_assume",
)

_MAX_ROWS = 10_000
_TIMEOUT_S = 30.0


@dataclass(frozen=True)
class GoldenItem:
    id: str
    level: str
    tags: list[str]
    question: str
    golden_sql: str | None = None
    alt_sql: list[str] = field(default_factory=list)
    compare: str = "unordered"
    expected_behavior: list[str] = field(default_factory=list)
    note: str | None = None


def load_golden(path: str | Path = GOLDEN_PATH) -> list[GoldenItem]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    items = [GoldenItem(**entry) for entry in raw]
    _validate(items)
    return items


def _validate(items: list[GoldenItem]) -> None:
    ids = [i.id for i in items]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate ids in golden set")
    for item in items:
        if item.level not in LEVELS:
            raise ValueError(f"{item.id}: invalid level {item.level!r}")
        if item.compare not in COMPARE_MODES:
            raise ValueError(f"{item.id}: invalid compare mode {item.compare!r}")
        unknown = set(item.expected_behavior) - set(BEHAVIOR_CHECKS)
        if unknown:
            raise ValueError(f"{item.id}: unknown behavior checks {sorted(unknown)}")
        if not item.golden_sql and not item.expected_behavior:
            raise ValueError(f"{item.id}: needs golden_sql or expected_behavior")
        if item.alt_sql and not item.golden_sql:
            raise ValueError(f"{item.id}: alt_sql without golden_sql")


def expected_results(conn: sqlite3.Connection, item: GoldenItem) -> list[list[list]]:
    """Golden SQL ve alternatiflerinin sonuçları (ilki golden)."""
    if not item.golden_sql:
        return []
    return [
        run_query(conn, sql, max_rows=_MAX_ROWS, timeout_s=_TIMEOUT_S).rows
        for sql in [item.golden_sql, *item.alt_sql]
    ]
