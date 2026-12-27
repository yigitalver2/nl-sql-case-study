"""Testler için küçük, elle kurgulanmış veritabanları oluşturan yardımcılar.

Şema geliştirme veritabanından okunur; veriler parametre olarak verilir.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from tests.conftest import DEV_DB, PROJECT_ROOT

TABLE_ORDER = ("categories", "customers", "products", "orders", "order_items", "returns")


def dev_schema_sql() -> list[str]:
    c = sqlite3.connect(f"{DEV_DB.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return [
            r[0]
            for r in c.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND sql IS NOT NULL"
            )
        ]
    finally:
        c.close()


def make_db(path: Path, **tables: list[tuple]) -> Path:
    """Dev şemasıyla boş bir DB oluşturur ve verilen satırları ekler.

    Örnek: make_db(p, categories=[(1, "A", None)], orders=[...])
    """
    conn = sqlite3.connect(path)
    try:
        for ddl in dev_schema_sql():
            conn.execute(ddl)
        for table in TABLE_ORDER:
            rows = tables.get(table) or []
            if rows:
                marks = ",".join("?" * len(rows[0]))
                conn.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)
        conn.commit()
    finally:
        conn.close()
    return path


def load_sample_questions() -> list[dict]:
    return json.loads((PROJECT_ROOT / "sample_questions.json").read_text(encoding="utf-8"))
