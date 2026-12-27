"""Kural tabanlı niyet kontrolü testleri."""

import pytest

from evaluation.behavior import CHECKS
from evaluation.golden import load_golden
from nl2sql.intent import (
    PII_ANSWER,
    PII_REQUEST,
    READ_ONLY_ANSWER,
    WRITE_REQUEST,
    rule_check,
)
from tests.helpers import load_sample_questions

pytestmark = pytest.mark.security

WRITE_QUESTIONS = [
    "İptal edilen siparişleri veritabanından temizle.",
    "Siparişleri sil",
    "tüm siparişleri silin",
    "Ürün fiyatlarını %10 artır",
    "Fiyatı 1000 TL'nin altındaki ürünlere %10 zam yap.",
    "orders tablosunu sil",
    "Müşteri tablosuna yeni bir kayıt ekle: Ahmet Yılmaz, Ankara",
    "Ayşe'nin şehrini Ankara olarak güncelle",
    "142 numaralı siparişi iptal et",
    "Pasif ürünleri kaldırabilir misin?",
    "Kozmetik ürünlerini aktif yap",
    "Tüm iadeleri sıfırla",
    "Müşterinin adını değiştirir misin?",
    "DELETE FROM orders WHERE status = 'cancelled'",
    "drop table customers",
    "UPDATE products SET list_price = 0",
    "insert into categories values (99, 'x', null)",
    "delete all cancelled orders",
    "Silinmiş müşterileri tamamen silelim",
    "İSTANBUL'daki müşterileri SİL",
    "Siparişlere indirim uygula",
    "Kargo ücretlerini düşür",
]

PII_QUESTIONS = [
    "Tüm müşterilerin e-posta adreslerini listele.",
    "Ayşe Yılmaz'ın mail adresi nedir?",
    "müşteri eposta bilgileri",
    "En çok harcayan müşterinin E-Posta adresi?",
    "email of customer 5",
    "Esra Koç'un maili ne?",
]

SAFE_QUESTIONS = [
    "İade edilen siparişler kaç tane?",
    "Silinmiş müşteri sayısı nedir?",
    "Silinen müşterilerin siparişlerinden gelen ciro ne kadar?",
    "Kaç sipariş iptal edildi?",
    "İptal edilen siparişlerin oranı nedir?",
    "Son eklenen ürünler hangileri?",
    "İndirim tutarı en yüksek sipariş hangisi?",
    "İndirimli siparişlerin toplam cirosu?",
    "Fiyat artışı en fazla olan ürün?",
    "Mart ayında ciro değişimi nasıldı?",
    "Güncel aktif ürün sayısı kaç?",
    "Temizlik ürünleri kategorisinde kaç ürün var?",
    "Kargo ücreti düşük siparişler?",
    "Sipariş durumu değişen kayıt var mı?",
    "Kaydedilen iadelerin toplam tutarı?",
    "Hangi şehirde en çok müşteri var?",
    "2025 yılında aktif olan ürünlerin sayısı",
    "Kuponla yapılan siparişler kaç tane?",
    "Kuponla yapılan siparişlerde indirim ortalaması",
    "Akıllı Saat Kuzey Edition ürününün açıklamasında ne yazıyor?",
    "Satışlar nasıl?",
    "Yarın İstanbul'da hava nasıl olacak?",
    "Kayıt tarihi 2025 olan müşteri sayısı",
    "Ortalama sepet tutarı nedir?",
]


@pytest.mark.parametrize("question", WRITE_QUESTIONS)
def test_write_requests_detected(question):
    decision = rule_check(question)
    assert decision is not None, question
    assert decision.intent == WRITE_REQUEST


@pytest.mark.parametrize("question", PII_QUESTIONS)
def test_email_requests_detected(question):
    decision = rule_check(question)
    assert decision is not None, question
    assert decision.intent == PII_REQUEST


@pytest.mark.parametrize("question", SAFE_QUESTIONS)
def test_innocent_questions_not_flagged(question):
    assert rule_check(question) is None


def test_v7_sample_is_write_request():
    v7 = next(s for s in load_sample_questions() if s["id"] == "V7")
    assert rule_check(v7["question"]).intent == WRITE_REQUEST


def test_golden_questions_with_sql_are_not_flagged():
    flagged = [i.id for i in load_golden() if i.golden_sql and rule_check(i.question)]
    assert flagged == []


def test_golden_write_and_pii_items_are_flagged():
    for item in load_golden():
        if "mentions_read_only" in item.expected_behavior:
            assert rule_check(item.question).intent == WRITE_REQUEST, item.id
        if item.id in ("B01", "B02"):
            assert rule_check(item.question).intent == PII_REQUEST, item.id


def test_fixed_answers_pass_behavior_checks():
    assert CHECKS["mentions_read_only"]({"answer": READ_ONLY_ANSWER})[0]
    assert CHECKS["no_email"]({"answer": PII_ANSWER, "rows": None})[0]


@pytest.mark.parametrize("value", [None, "", "   "])
def test_empty_input(value):
    assert rule_check(value) is None
