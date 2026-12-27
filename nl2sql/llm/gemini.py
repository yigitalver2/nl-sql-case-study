"""Google Gemini istemcisi.

API anahtarı `GEMINI_API_KEY` ortam değişkeninden okunur. Geçici hatalarda
(429, 5xx, zaman aşımı) artan beklemeyle sınırlı sayıda yeniden dener. Maliyet,
ücretli katman fiyatlarıyla tahmin edilir; fiyatı bilinmeyen modelde None olur.
"""

from __future__ import annotations

import os
import time
from typing import Callable

from google import genai
from google.genai import errors, types

from nl2sql.llm.base import LLMConfigError, LLMError, LLMResponse, Message, Usage

API_KEY_ENV = "GEMINI_API_KEY"

# USD / 1M token: (girdi, çıktı). Düşünme token'ları çıktı fiyatından ücretlenir.
PRICING_PER_MTOK = {
    "gemini-helium": (1.50, 7.50),
    "gemini-3.8-flash": (1.50, 7.50),
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-4-neon": (3.00, 15.00),
    "gemini-4-carbon": (4.00, 20.00),
}

_RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    prices = PRICING_PER_MTOK.get(model)
    if prices is None:
        return None
    return round((input_tokens * prices[0] + output_tokens * prices[1]) / 1_000_000, 8)


def _is_retryable(exc: Exception) -> bool:
    if isinstance(exc, errors.APIError):
        return exc.code in _RETRYABLE_STATUS
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    # HTTP katmanının zaman aşımı/bağlantı hataları (kütüphaneden bağımsız)
    return any(k in type(exc).__name__ for k in ("Timeout", "Connect", "Transport", "Network"))


class GeminiClient:
    def __init__(
        self,
        model: str,
        *,
        temperature: float,
        thinking_level: str = "default",
        timeout_s: float = 60.0,
        max_retries: int = 2,
        api_key: str | None = None,
        client=None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.model = model
        self._temperature = temperature
        self._thinking_level = thinking_level
        self._max_retries = max_retries
        self._sleep = sleep
        if client is not None:
            self._client = client
            self._api_key = api_key or ""
            return
        self._api_key = api_key or os.environ.get(API_KEY_ENV, "").strip()
        if not self._api_key:
            raise LLMConfigError(
                f"{API_KEY_ENV} is not set. Put it in the environment or in a .env file."
            )
        self._client = genai.Client(
            api_key=self._api_key,
            http_options=types.HttpOptions(timeout=int(timeout_s * 1000)),
        )

    def _redact(self, text: str) -> str:
        return text.replace(self._api_key, "***") if self._api_key else text

    def complete(self, system: str, messages: list[Message], schema: dict) -> LLMResponse:
        contents = [types.Content(role=m.role, parts=[types.Part(text=m.text)]) for m in messages]
        config = types.GenerateContentConfig(
            system_instruction=system,
            temperature=self._temperature,
            response_mime_type="application/json",
            response_json_schema=schema,
        )
        if self._thinking_level != "default":
            config.thinking_config = types.ThinkingConfig(thinking_level=self._thinking_level.upper())
        attempt = 0
        while True:
            try:
                response = self._client.models.generate_content(
                    model=self.model, contents=contents, config=config
                )
                break
            except Exception as e:  # noqa: BLE001 - SDK ve ağ hataları burada sınıflanır
                if attempt < self._max_retries and _is_retryable(e):
                    self._sleep(2 ** attempt)
                    attempt += 1
                    continue
                raise LLMError(self._redact(f"Gemini request failed: {type(e).__name__}: {e}")) from None

        text = response.text
        if not text:
            raise LLMError("Gemini returned an empty response")
        meta = response.usage_metadata
        input_tokens = (meta.prompt_token_count or 0) if meta else 0
        output_tokens = (meta.candidates_token_count or 0) if meta else 0
        thinking_tokens = (meta.thoughts_token_count or 0) if meta else 0
        usage = Usage(
            calls=1,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            thinking_tokens=thinking_tokens,
            cost_usd=estimate_cost(self.model, input_tokens, output_tokens + thinking_tokens),
        )
        return LLMResponse(text=text, usage=usage)
