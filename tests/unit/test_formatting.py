"""Türkçe sayı biçimlendirme testleri."""

import pytest

from nl2sql.formatting import format_cell, format_number, format_rows


@pytest.mark.parametrize(
    "value,expected",
    [
        (7658155.47, "7.658.155,47"),
        (418116.20999999996, "418.116,21"),
        (0.5, "0,50"),
        (-1234.5, "-1.234,50"),
        (1461, "1.461"),
        (999, "999"),
        (1000000, "1.000.000"),
        (-5000, "-5.000"),
        (12.0, "12"),
        (0, "0"),
    ],
)
def test_format_number(value, expected):
    assert format_number(value) == expected


@pytest.mark.parametrize(
    "value,column,expected",
    [
        (2025, "order_year_tr", "2025"),
        (1042, "product_id", "1042"),
        (12, "order_month_num_tr", "12"),
        (15000, "musteri_sayisi", "15.000"),
        (None, "x", "-"),
        (True, "x", "1"),
        ("İstanbul", "city", "İstanbul"),
        ("a\nb\tc", "x", "a b c"),
        (b"\x00", "x", "<binary>"),
        (3038018.39, "ciro", "3.038.018,39"),
    ],
)
def test_format_cell(value, column, expected):
    assert format_cell(value, column) == expected


def test_format_cell_truncates_long_text():
    assert len(format_cell("x" * 500, "desc", max_len=50)) <= 50


def test_format_rows_limits():
    rows = [[i, i * 1000.5] for i in range(30)]
    out = format_rows(["customer_id", "ciro"], rows, limit=5)
    assert len(out) == 5
    assert out[2] == ["2", "2.001"]
