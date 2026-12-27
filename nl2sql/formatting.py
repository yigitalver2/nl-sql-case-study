"""Sonuç değerlerinin Türkçe biçimde metne çevrilmesi.

7658155.47 → "7.658.155,47", 1461 → "1.461". Kimlik, yıl ve ay sütunlarındaki
tam sayılar olduğu gibi bırakılır (2025 → "2025", product_id 1042 → "1042").
"""

from __future__ import annotations

import re

from nl2sql.db.catalog import clean_value

_RAW_INT_TOKENS = {"id", "year", "yil", "month", "ay", "num", "no", "kod", "code"}
_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")


def _is_raw_int_column(column: str | None) -> bool:
    if not column:
        return False
    tokens = [t for t in _TOKEN_SPLIT.split(column.lower()) if t]
    return any(t in _RAW_INT_TOKENS for t in tokens)


def _group_thousands(digits: str) -> str:
    out = []
    for i, ch in enumerate(reversed(digits)):
        if i and i % 3 == 0:
            out.append(".")
        out.append(ch)
    return "".join(reversed(out))


def format_number(value: float | int, decimals: int = 2) -> str:
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, int):
        sign = "-" if value < 0 else ""
        return sign + _group_thousands(str(abs(value)))
    if value != value or value in (float("inf"), float("-inf")):
        return str(value)
    if float(value).is_integer() and abs(value) < 1e15:
        return format_number(int(value))
    text = f"{abs(value):.{decimals}f}"
    whole, frac = text.split(".")
    sign = "-" if value < 0 else ""
    return f"{sign}{_group_thousands(whole)},{frac}"


def format_cell(value, column: str | None = None, max_len: int = 200) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, int):
        return str(value) if _is_raw_int_column(column) else format_number(value)
    if isinstance(value, float):
        return format_number(value)
    if isinstance(value, bytes):
        return "<binary>"
    return clean_value(str(value), max_len=max_len)


def format_rows(columns: list[str], rows: list[list], limit: int) -> list[list[str]]:
    return [[format_cell(v, c) for v, c in zip(row, columns)] for row in rows[:limit]]
