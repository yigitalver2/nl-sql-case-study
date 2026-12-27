"""Uygulama ayarları.

Model ayarları (model, temperature, thinking level) önce ortam değişkeninden
(.env dahil) okunur; tanımlı değilse repodaki `.env.example` dosyasındaki
değer kullanılır. İkisinde de yoksa ya da değer geçersizse ConfigError
fırlatılır. Sorgu limitleri gibi değiştirilmesi beklenmeyen değerler aşağıdaki
sabitlerdir.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from nl2sql.env import read_env_file

DEFAULTS_FILE = Path(__file__).resolve().parent.parent / ".env.example"

QUERY_TIMEOUT_S = 5.0        # tek bir sorgunun en uzun çalışma süresi (sn)
MAX_ROWS = 1000              # döndürülecek en fazla satır
MAX_REPAIR = 2               # hatalı SQL için en fazla düzeltme denemesi
ANSWER_PREVIEW_ROWS = 20     # cevap üretimi için modele gösterilen satır sayısı
UI_DB = "ecommerce_dev.db"   # web arayüzünün açtığı veritabanı (proje köküne göre)

THINKING_LEVELS = ("default", "minimal", "low", "medium", "high", "xhigh")


class ConfigError(ValueError):
    """Invalid or missing configuration value."""


@dataclass(frozen=True)
class Settings:
    model: str                 # kullanılan dil modeli
    temperature: float         # model sıcaklığı
    thinking_level: str        # "default" ise modele gönderilmez
    query_timeout_s: float = QUERY_TIMEOUT_S
    max_rows: int = MAX_ROWS
    max_repair: int = MAX_REPAIR
    answer_preview_rows: int = ANSWER_PREVIEW_ROWS
    ui_db: str = UI_DB

    @classmethod
    def from_env(cls, defaults_file: str | Path = DEFAULTS_FILE) -> "Settings":
        defaults = read_env_file(defaults_file)

        def read(name: str) -> str:
            raw = (os.environ.get(name) or "").strip() or defaults.get(name, "")
            if not raw:
                raise ConfigError(f"{name} is not set. Add it to .env (see .env.example).")
            return raw

        raw_temperature = read("MODEL_TEMPERATURE")
        try:
            temperature = float(raw_temperature)
        except ValueError as e:
            raise ConfigError(f"MODEL_TEMPERATURE must be a number, got: {raw_temperature!r}") from e
        if not 0.0 <= temperature <= 2.0:
            raise ConfigError(f"MODEL_TEMPERATURE must be within 0..2, got: {temperature}")

        thinking_level = read("THINKING_LEVEL").lower()
        if thinking_level not in THINKING_LEVELS:
            raise ConfigError(
                f"THINKING_LEVEL must be one of {', '.join(THINKING_LEVELS)}, got: {thinking_level!r}"
            )

        return cls(model=read("GEMINI_MODEL"), temperature=temperature, thinking_level=thinking_level)
