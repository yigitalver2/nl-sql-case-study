"""Sorgu sonuçlarının beklenen sonuçlarla karşılaştırılması.

Kurallar:
  - Sayılar tolerans ile karşılaştırılır (varsayılan ±0.01).
  - Metinler `normalize_tr` ile karşılaştırılır ("İstanbul" == "ISTANBUL ").
  - Sayıya benzeyen metinler sayı olarak karşılaştırılır ("2025" == 2025).
  - Sonuçta beklenenden fazla sütun olabilir; beklenen sütunlar herhangi bir
    sırayla sonuç sütunlarına eşlenebiliyorsa eşleşme kabul edilir.
  - Kipler: unordered (satır sırası önemsiz), ordered, first_row (yalnızca ilk satır).
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import permutations

from nl2sql.db.text_functions import normalize_tr

DEFAULT_TOLERANCE = 0.01
_MAX_PERMUTATION_WIDTH = 8


@dataclass(frozen=True)
class CompareResult:
    match: bool
    reason: str = ""


def _as_number(value):
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip().replace(",", "."))
        except ValueError:
            return None
    return None


def cells_equal(expected, actual, tol: float = DEFAULT_TOLERANCE) -> bool:
    if expected is None or actual is None:
        return expected is None and actual is None
    e_num, a_num = _as_number(expected), _as_number(actual)
    if e_num is not None and a_num is not None:
        return abs(e_num - a_num) <= max(tol, 1e-9 * max(abs(e_num), abs(a_num)))
    return normalize_tr(str(expected)) == normalize_tr(str(actual))


def _sort_key(row: list) -> tuple:
    key = []
    for v in row:
        num = _as_number(v)
        if num is not None:
            key.append((0, round(num, 1), ""))
        elif v is None:
            key.append((1, 0.0, ""))
        else:
            key.append((2, 0.0, normalize_tr(str(v))))
    return tuple(key)


def _rows_equal(expected: list[list], actual: list[list], ordered: bool, tol: float) -> bool:
    if not ordered:
        expected = sorted(expected, key=_sort_key)
        actual = sorted(actual, key=_sort_key)
    return all(
        all(cells_equal(e, a, tol) for e, a in zip(er, ar))
        for er, ar in zip(expected, actual)
    )


def _column_mappings(n_expected: int, n_actual: int):
    identity = tuple(range(n_expected))
    yield identity
    if n_actual > _MAX_PERMUTATION_WIDTH:
        return
    for mapping in permutations(range(n_actual), n_expected):
        if mapping != identity:
            yield mapping


def compare_rows(
    expected: list[list],
    actual: list[list] | None,
    mode: str = "unordered",
    tol: float = DEFAULT_TOLERANCE,
) -> CompareResult:
    if actual is None:
        return CompareResult(False, "no rows returned")
    if mode == "first_row":
        expected, actual = expected[:1], actual[:1]
    if len(expected) != len(actual):
        return CompareResult(False, f"row count {len(actual)} != expected {len(expected)}")
    if not expected:
        return CompareResult(True)

    n_expected = len(expected[0])
    n_actual = min(len(r) for r in actual)
    if n_actual < n_expected:
        return CompareResult(False, f"column count {n_actual} < expected {n_expected}")

    ordered = mode in ("ordered", "first_row")
    for mapping in _column_mappings(n_expected, n_actual):
        projected = [[row[i] for i in mapping] for row in actual]
        if _rows_equal(expected, projected, ordered, tol):
            return CompareResult(True)
    return CompareResult(False, "values differ")


def compare_any(
    candidates: list[list[list]],
    actual: list[list] | None,
    mode: str = "unordered",
    tol: float = DEFAULT_TOLERANCE,
) -> tuple[CompareResult, int | None]:
    """Sonucu beklenen alternatiflerden herhangi biriyle eşleştirir.

    (sonuç, eşleşen alternatifin indeksi) döndürür; 0 golden demektir.
    """
    last = CompareResult(False, "no expected results")
    for idx, expected in enumerate(candidates):
        last = compare_rows(expected, actual, mode, tol)
        if last.match:
            return last, idx
    return last, None
