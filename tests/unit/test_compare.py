"""Sonuç karşılaştırıcı testleri."""

import pytest

from evaluation.compare import cells_equal, compare_any, compare_rows


@pytest.mark.parametrize(
    "expected,actual",
    [
        (7658155.47, 7658155.47),
        (418116.21, 418116.20999999996),
        (100, 100.004),
        (107, "107"),
        (2025, "2025"),
        ("İstanbul", "ISTANBUL "),
        ("Telefon Kılıfı Pro 2025", "telefon kilifi pro 2025"),
        (None, None),
        (True, 1),
    ],
)
def test_cells_equal(expected, actual):
    assert cells_equal(expected, actual)


@pytest.mark.parametrize(
    "expected,actual",
    [(100, 100.02), (9.02, 0.0902), ("Moda", "Erkek Giyim"), (None, 0), (0, None), ("a", None)],
)
def test_cells_not_equal(expected, actual):
    assert not cells_equal(expected, actual)


def test_unordered_ignores_row_order():
    assert compare_rows([[1, "a"], [2, "b"]], [[2, "b"], [1, "a"]]).match


def test_ordered_requires_row_order():
    assert not compare_rows([[1, "a"], [2, "b"]], [[2, "b"], [1, "a"]], mode="ordered").match


def test_first_row_mode_ignores_rest():
    assert compare_rows([["Esra Koç", 176029.12]], [["Esra Koç", 176029.12], ["X", 1]], mode="first_row").match


def test_extra_columns_allowed():
    assert compare_rows([["Esra Koç", 176029.12]], [[421, "Esra Koç", 176029.12]]).match


def test_columns_in_different_order():
    assert compare_rows([["2025-01", 430492.71]], [[430492.71, "2025-01"]]).match


def test_missing_columns_fail():
    r = compare_rows([["2025-01", 430492.71]], [["2025-01"]])
    assert not r.match
    assert "column" in r.reason


def test_row_count_mismatch_fails():
    r = compare_rows([[1], [2]], [[1]])
    assert not r.match
    assert "row count" in r.reason


def test_none_actual_fails():
    assert not compare_rows([[1]], None).match


def test_empty_both_match():
    assert compare_rows([], []).match


def test_monthly_series():
    expected = [["2025-01", 430492.71], ["2025-02", 418116.21]]
    assert compare_rows(expected, [["2025-01", 430492.7100001], ["2025-02", 418116.21]], mode="ordered").match
    assert not compare_rows(expected, [["2025-01", 444364.62], ["2025-02", 407121.25]], mode="ordered").match


def test_compare_any_reports_matched_alternative():
    candidates = [[["Erkek Giyim", 126]], [["Moda", 245]], [["Ayakkabı", 190787.89]]]
    result, idx = compare_any(candidates, [["Moda", 245]], mode="first_row")
    assert result.match
    assert idx == 1


def test_compare_any_no_match():
    result, idx = compare_any([[[1]], [[2]]], [[3]])
    assert not result.match
    assert idx is None
