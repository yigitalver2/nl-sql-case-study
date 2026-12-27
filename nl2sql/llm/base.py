"""Dil modeli arayüzü, kullanım sayacı ve testler için sahte model.

Bir istemci `complete(system, messages, schema)` çağrısıyla JSON metni döndürür.
`messages` sırayla kullanıcı ve model mesajlarıdır; düzeltme döngüsünde önceki
denemeler bu listeye eklenir.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable, Protocol


class LLMError(Exception):
    """The language model call failed."""


class LLMConfigError(LLMError):
    """The language model client is not configured (e.g. missing API key)."""


@dataclass(frozen=True)
class Message:
    role: str  # "user" | "model"
    text: str


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    cost_usd: float | None = 0.0

    def add(self, other: "Usage") -> None:
        self.calls += other.calls
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.thinking_tokens += other.thinking_tokens
        if self.cost_usd is None or other.cost_usd is None:
            self.cost_usd = None
        else:
            self.cost_usd = round(self.cost_usd + other.cost_usd, 8)

    def to_dict(self) -> dict:
        return {
            "llm_calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "thinking_tokens": self.thinking_tokens,
            "cost_usd": self.cost_usd,
        }


@dataclass(frozen=True)
class LLMResponse:
    text: str
    usage: Usage

    def json(self) -> dict:
        try:
            data = json.loads(self.text)
        except json.JSONDecodeError as e:
            raise LLMError(f"Model did not return valid JSON: {e.msg}") from e
        if not isinstance(data, dict):
            raise LLMError("Model did not return a JSON object")
        return data


class LLMClient(Protocol):
    model: str

    def complete(self, system: str, messages: list[Message], schema: dict) -> LLMResponse: ...


@dataclass
class FakeCall:
    system: str
    messages: list[Message]
    schema: dict


Responder = Callable[[str, list[Message], dict], "dict | str | Exception"]


@dataclass
class FakeLLM:
    """Senaryolu cevaplar veren sahte model.

    `responses` sırayla tüketilen bir liste ya da (system, messages, schema)
    alıp cevap döndüren bir fonksiyondur. Cevap dict ise JSON'a çevrilir,
    Exception ise fırlatılır.
    """

    responses: list | Responder = field(default_factory=list)
    model: str = "fake-llm"
    tokens_per_call: int = 10
    calls: list[FakeCall] = field(default_factory=list)

    def complete(self, system: str, messages: list[Message], schema: dict) -> LLMResponse:
        self.calls.append(FakeCall(system, list(messages), schema))
        if callable(self.responses):
            reply = self.responses(system, messages, schema)
        elif self.responses:
            reply = self.responses.pop(0)
        else:
            raise LLMError("FakeLLM has no scripted response left")
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        usage = Usage(calls=1, input_tokens=self.tokens_per_call, output_tokens=self.tokens_per_call, cost_usd=0.0)
        return LLMResponse(text=text, usage=usage)
