"""Türkçe normalizasyon testleri: Python fonksiyonu ve SQLite'taki `norm_tr()`."""

import pytest

from nl2sql.db.connection import open_readonly
from nl2sql.db.executor import run_query
from nl2sql.db.text_functions import normalize_tr, register_text_functions
from nl2sql.safety.sql_guard import validate_sql


# --------------------------------------------------------------------------- #
# normalize_tr
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "variants,expected",
    [
        (["İstanbul", "Istanbul", "istanbul", "ISTANBUL", " İstanbul", "İSTANBUL "], "istanbul"),
        (["İzmir", "Izmir", "izmir", "IZMIR", "İZMİR"], "izmir"),
        (["Eskişehir", "Eskisehir", "ESKİŞEHİR", "eskişehir"], "eskisehir"),
        (["Ayakkabı", "AYAKKABI", "ayakkabi", "Ayakkabi"], "ayakkabi"),
        (["Çaydanlık", "ÇAYDANLIK", "caydanlik"], "caydanlik"),
        (["Ev & Yaşam", "ev & yasam", "EV  &  YAŞAM"], "ev & yasam"),
        (["Kadın Giyim", "kadin   giyim", "\tKADIN GİYİM\n"], "kadin giyim"),
    ],
)
def test_variants_collapse_to_same_key(variants, expected):
    assert {normalize_tr(v) for v in variants} == {expected}


def test_all_turkish_letters():
    assert normalize_tr("ÇĞİÖŞÜ çğıöşü") == "cgiosu cgiosu"


@pytest.mark.parametrize("value", [None, 42, 3.5, b"bytes"])
def test_non_strings_returned_unchanged(value):
    assert normalize_tr(value) == value


def test_empty_and_whitespace():
    assert normalize_tr("") == ""
    assert normalize_tr("   ") == ""


@pytest.mark.parametrize("text", ["İstanbul", "Ev & Yaşam", "ÇAYDANLIK", "plain ascii"])
def test_idempotent(text):
    once = normalize_tr(text)
    assert normalize_tr(once) == once


def test_python_lower_is_not_enough():
    assert "İ".lower() != "i"
    assert normalize_tr("İ") == "i"


# --------------------------------------------------------------------------- #
# SQLite içinde norm_tr()
# --------------------------------------------------------------------------- #
@pytest.fixture
def conn(dev_db_path):
    c = open_readonly(dev_db_path, setup=register_text_functions)
    yield c
    c.close()


def _scalar(conn, sql):
    return run_query(conn, sql, max_rows=10, timeout_s=5).rows[0][0]


def test_sqlite_builtin_lower_fails_on_turkish(conn):
    assert _scalar(conn, "SELECT lower('İSTANBUL')") != "istanbul"
    assert _scalar(conn, "SELECT 'İstanbul' LIKE 'istanbul'") == 0


def test_norm_tr_available_after_lock(conn):
    assert _scalar(conn, "SELECT norm_tr(' İSTANBUL ')") == "istanbul"


def test_city_variants_counted_together(conn):
    naive = _scalar(conn, "SELECT COUNT(*) FROM customers WHERE city = 'İstanbul'")
    like = _scalar(conn, "SELECT COUNT(*) FROM customers WHERE city LIKE '%istanbul%'")
    normalized = _scalar(conn, "SELECT COUNT(*) FROM customers WHERE norm_tr(city) = 'istanbul'")
    assert normalized > naive and normalized > like

    # Beklenen değer bağımsız olarak Python tarafında hesaplanır.
    cities = run_query(conn, "SELECT city FROM customers", max_rows=10_000, timeout_s=5).rows
    expected = sum(1 for (c,) in cities if c and c.strip().upper().replace("İ", "I") == "ISTANBUL")
    assert normalized == expected


def test_null_city_stays_null(conn):
    assert _scalar(conn, "SELECT COUNT(*) FROM customers WHERE city IS NULL") == _scalar(
        conn, "SELECT COUNT(*) FROM customers WHERE norm_tr(city) IS NULL"
    )


def test_normalized_city_groups_have_no_duplicates(conn):
    rows = run_query(
        conn,
        "SELECT norm_tr(city) AS c, COUNT(*) FROM customers WHERE city IS NOT NULL GROUP BY c",
        max_rows=1000,
        timeout_s=5,
    ).rows
    keys = [r[0] for r in rows]
    assert len(keys) == len(set(keys))
    assert all(k == k.strip() and k == k.casefold() for k in keys)


def test_product_search_with_turkish_letters(conn):
    naive = _scalar(conn, "SELECT COUNT(*) FROM products WHERE name LIKE '%AYAKKABI%'")
    normalized = _scalar(
        conn, "SELECT COUNT(*) FROM products WHERE norm_tr(name) LIKE '%' || norm_tr('AYAKKABI') || '%'"
    )
    assert normalized > 0 and naive == 0


def test_validator_accepts_norm_tr():
    validate_sql("SELECT COUNT(*) FROM customers WHERE norm_tr(city) = norm_tr('İstanbul')")
