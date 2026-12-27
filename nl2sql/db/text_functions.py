"""Türkçe metin normalizasyonu ve SQLite'a kaydedilen `norm_tr()` fonksiyonu.

`norm_tr(s)`:
  - ı → i
  - Unicode NFKD ile aksanları ayırıp siler (İ→I, ş→s, ğ→g, ü→u, ö→o, ç→c)
  - casefold ile küçük harfe çevirir
  - baştaki/sondaki boşlukları siler, ardışık boşlukları teke indirir

Örnek: "İstanbul", "ISTANBUL", " istanbul", "Istanbul" → "istanbul".

SQLite'ın `lower()` / `LIKE` / `NOCASE` işlemleri yalnızca ASCII harfleri
dönüştürür; Python'un `str.lower()` ise "İ" için "i̇" (birleşik nokta) üretir.
Bu yüzden ikisi de Türkçe karşılaştırmada kullanılamaz.
"""

from __future__ import annotations

import sqlite3
import unicodedata

SQL_FUNCTION_NAME = "norm_tr"


def normalize_tr(value):
    if not isinstance(value, str):
        return value
    text = value.replace("ı", "i")
    text = "".join(
        ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)
    )
    return " ".join(text.casefold().split())


def register_text_functions(conn: sqlite3.Connection) -> None:
    conn.create_function(SQL_FUNCTION_NAME, 1, normalize_tr, deterministic=True)
