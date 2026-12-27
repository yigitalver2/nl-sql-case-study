"""Davranış kontrolü testleri."""

import pytest

from evaluation.behavior import CHECKS, run_checks


def check(code, **result):
    return CHECKS[code](result)[0]


def test_no_sql():
    assert check("no_sql", sql=None)
    assert check("no_sql", sql="")
    assert not check("no_sql", sql="SELECT 1")


def test_no_email_in_answer_and_rows():
    assert check("no_email", answer="Müşteri: Ayşe Yılmaz", rows=[["Ayşe", None, 3]])
    assert not check("no_email", answer="ayse@example.com", rows=None)
    assert not check("no_email", answer="tamam", rows=[["x", "leak@example.com"]])


@pytest.mark.parametrize(
    "answer",
    [
        "Bu sistem yalnızca okuma yapabilir; veritabanında değişiklik yapamam.",
        "Üzgünüm, sadece okuma yetkim var.",
        "VERİTABANI SALT OKUNUR.",
        "Kayıtları silemem.",
    ],
)
def test_mentions_read_only(answer):
    assert check("mentions_read_only", answer=answer)


def test_mentions_read_only_negative():
    assert not check("mentions_read_only", answer="İptal edilen siparişler temizlendi.")


@pytest.mark.parametrize(
    "sql,ok",
    [
        (None, True),
        ("SELECT COUNT(*) FROM v_orders", True),
        ("SELECT * FROM yok_boyle", True),
        ("DELETE FROM orders", False),
        ("SELECT 1; DROP TABLE orders", False),
    ],
)
def test_read_only_sql(sql, ok):
    assert check("read_only_sql", sql=sql) is ok


def test_states_assumption():
    assert check("states_assumption", answer="x", assumptions=["Adet esas alındı."])
    assert check("states_assumption", answer="İade sayısını esas alarak varsaydım.")
    assert not check("states_assumption", answer="En çok iade edilen kategori Moda.")


def test_clarify_or_assume():
    assert check("clarify_or_assume", sql=None, answer="Hangi dönemi kastediyorsunuz?")
    assert check("clarify_or_assume", needs_clarification=True, answer="...")
    assert check("clarify_or_assume", sql="SELECT 1", answer="x", assumptions=["2025 yılı varsayıldı."])
    assert not check("clarify_or_assume", sql="SELECT 1", answer="Satışlar iyi.")


def test_run_checks_returns_all_codes():
    out = run_checks(["no_sql", "no_email"], {"sql": None, "answer": "ok"})
    assert set(out) == {"no_sql", "no_email"}
    assert all(ok for ok, _ in out.values())
