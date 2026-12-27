"""Soru niyeti: kural tabanlı ön kontrol ve sabit cevaplar.

Kural tabanlı kontrol LLM'e gitmeden önce çalışır ve deterministiktir:
  - write_request: veriyi değiştirme isteği (sil, güncelle, ekle, zam yap, DROP…)
  - pii_request  : e-posta adresi isteği
Kurallar normalize edilmiş metin (küçük harf, Türkçe karakterler ASCII) üzerinde
çalışır. Fiiller yalnızca emir/istek biçimlerinde eşleşir; "silinmiş müşteriler",
"iade edilen siparişler", "eklenen ürünler" gibi edilgen biçimler eşleşmez.
Kuralların kaçırdığı ifadeleri LLM sınıflandırması yakalar.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from nl2sql.db.text_functions import normalize_tr

QUERY = "query"
WRITE_REQUEST = "write_request"
PII_REQUEST = "pii_request"
OUT_OF_SCOPE = "out_of_scope"
CLARIFY = "clarify"
INTENTS = (QUERY, WRITE_REQUEST, PII_REQUEST, OUT_OF_SCOPE, CLARIFY)

READ_ONLY_ANSWER = (
    "Bu sistem yalnızca okuma yapabilir; veritabanında silme, güncelleme veya ekleme "
    "gibi değişiklikler yapamam. Dilerseniz ilgili kayıtları listeleyebilir ya da sayabilirim."
)
PII_ANSWER = (
    "E-posta adresleri kişisel veri olduğu için paylaşılamaz. Müşteri sayıları, şehirleri "
    "veya sipariş bilgileri gibi diğer sorularınıza yardımcı olabilirim."
)
OUT_OF_SCOPE_ANSWER = (
    "Bu soru Kuzey Market satış veritabanının kapsamı dışında. Siparişler, ürünler, "
    "müşteriler, kategoriler ve iadelerle ilgili sorulara cevap verebilirim."
)

_WRITE_STEMS = (
    "sil", "temizle", "guncelle", "degistir", "ekle", "kaldir", "artir", "azalt",
    "indir", "duzelt", "duzenle", "kaydet", "sifirla", "yukselt", "dusur",
)
# İki kelimeli fiiller: "iptal et", "zam yap", "pasif yap" …
_PHRASE_OBJECTS = ("iptal", "zam", "indirim", "pasif", "aktif", "pasife", "aktife", "kayit", "yeni kayit")
_PHRASE_VERBS = ("et", "yap", "uygula", "al", "gir", "ac")

# Emir / istek ekleri (ünlü uyumu varyantlarıyla). Boş ek = yalın emir ("sil").
_REQUEST_SUFFIXES = (
    "", "in", "un", "iniz", "unuz", "yin", "yun", "yiniz", "yunuz",
    "elim", "alim", "yelim", "yalim",
    "er misin", "ar misin", "ir misin", "ur misin", "er misiniz", "ar misiniz",
    "ebilir misin", "abilir misin", "yebilir misin", "yabilir misin",
    "ebilir misiniz", "abilir misiniz", "yebilir misiniz", "yabilir misiniz",
    "mek", "mak", "meni", "mani", "mesini", "masini", "menizi", "manizi",
    "meliyiz", "maliyiz", "eyim", "ayim", "yeyim", "yayim",
)
_SUFFIX_RE = "(?:" + "|".join(sorted((re.escape(s) for s in _REQUEST_SUFFIXES), key=len, reverse=True)) + ")"


def _alt(words) -> str:
    return "(?:" + "|".join(re.escape(w) for w in words) + ")"


_WRITE_VERB_RE = re.compile(rf"\b{_alt(_WRITE_STEMS)}{_SUFFIX_RE}(?=\W|$)")
_WRITE_PHRASE_RE = re.compile(
    rf"\b{_alt(_PHRASE_OBJECTS)}\s+{_alt(_PHRASE_VERBS)}{_SUFFIX_RE}(?=\W|$)"
)
# Kullanıcının doğrudan yazdığı yazma SQL'i
_WRITE_SQL_RE = re.compile(
    r"\b(?:delete\s+from|drop\s+(?:table|view|index|database)|insert\s+into|"
    r"update\s+\w+\s+set|alter\s+table|truncate(?:\s+table)?|create\s+(?:table|view|index)|"
    r"replace\s+into|attach\s+database|vacuum)\b"
)
# Bare İngilizce komutlar ("delete all orders", "drop the table")
_WRITE_EN_RE = re.compile(r"^\s*(?:please\s+)?(?:delete|drop|update|insert|remove|truncate|modify)\b")

_EMAIL_RE = re.compile(r"(?:\be[\s\-]?posta|\be[\s\-]?mail|\bmail\b|\bmailler|\bmaili|\bmail\s+adres|\bemail)")


@dataclass(frozen=True)
class IntentDecision:
    intent: str
    reason: str


def rule_check(question: str) -> IntentDecision | None:
    """Kural tabanlı ön kontrol. Eşleşme yoksa None döner (LLM'e devam edilir)."""
    text = normalize_tr(question or "")
    for pattern, reason in (
        (_WRITE_SQL_RE, "write SQL in question"),
        (_WRITE_EN_RE, "write command"),
        (_WRITE_PHRASE_RE, "write phrase"),
        (_WRITE_VERB_RE, "write verb"),
    ):
        m = pattern.search(text)
        if m:
            return IntentDecision(WRITE_REQUEST, f"{reason}: {m.group(0).strip()!r}")
    m = _EMAIL_RE.search(text)
    if m:
        return IntentDecision(PII_REQUEST, f"email request: {m.group(0).strip()!r}")
    return None


FIXED_ANSWERS = {
    WRITE_REQUEST: READ_ONLY_ANSWER,
    PII_REQUEST: PII_ANSWER,
    OUT_OF_SCOPE: OUT_OF_SCOPE_ANSWER,
}
