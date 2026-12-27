"""Dil modeli katmanı testleri (ağ erişimi yok)."""

import json
import os
from types import SimpleNamespace

import pytest
from google.genai import errors

from nl2sql.config import Settings
from nl2sql.env import load_dotenv
from nl2sql.llm.base import FakeLLM, LLMConfigError, LLMError, LLMResponse, Message, Usage
from nl2sql.llm.gemini import API_KEY_ENV, GeminiClient, estimate_cost

SECRET = "AIzaTEST-secret-value-1234567890"


# --------------------------------------------------------------------------- #
# Ayarlar ve .env
# --------------------------------------------------------------------------- #
def test_settings_model_defaults(monkeypatch):
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    s = Settings.from_env()
    assert (s.model, s.max_repair, s.answer_preview_rows) == ("gemini-helium", 2, 20)


def test_settings_model_override(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
    assert Settings.from_env().model == "gemini-3.5-flash-lite"


def test_load_dotenv(tmp_path, monkeypatch):
    monkeypatch.delenv("X_TEST_A", raising=False)
    monkeypatch.delenv("X_TEST_B", raising=False)
    monkeypatch.setenv("X_TEST_C", "keep")
    env = tmp_path / ".env"
    env.write_text('# comment\n\nX_TEST_A=1\nexport X_TEST_B="two words"\nX_TEST_C=override\nbroken line\n')
    loaded = load_dotenv(env)
    assert sorted(loaded) == ["X_TEST_A", "X_TEST_B"]
    assert os.environ["X_TEST_A"] == "1"
    assert os.environ["X_TEST_B"] == "two words"
    assert os.environ["X_TEST_C"] == "keep"


def test_load_dotenv_missing_file(tmp_path):
    assert load_dotenv(tmp_path / "nope.env") == []


# --------------------------------------------------------------------------- #
# Usage ve LLMResponse
# --------------------------------------------------------------------------- #
def test_usage_accumulates():
    total = Usage()
    total.add(Usage(calls=1, input_tokens=100, output_tokens=10, thinking_tokens=5, cost_usd=0.001))
    total.add(Usage(calls=1, input_tokens=50, output_tokens=5, cost_usd=0.0005))
    assert total.to_dict() == {
        "llm_calls": 2, "input_tokens": 150, "output_tokens": 15,
        "thinking_tokens": 5, "cost_usd": 0.0015,
    }


def test_usage_unknown_cost_propagates():
    total = Usage()
    total.add(Usage(calls=1, cost_usd=None))
    total.add(Usage(calls=1, cost_usd=0.1))
    assert total.cost_usd is None


def test_response_json_errors():
    with pytest.raises(LLMError):
        LLMResponse("not json", Usage()).json()
    with pytest.raises(LLMError):
        LLMResponse("[1, 2]", Usage()).json()
    assert LLMResponse('{"a": 1}', Usage()).json() == {"a": 1}


# --------------------------------------------------------------------------- #
# FakeLLM
# --------------------------------------------------------------------------- #
def test_fake_llm_scripted_sequence():
    llm = FakeLLM([{"sql": "SELECT 1"}, "raw text", LLMError("boom")])
    assert llm.complete("s", [Message("user", "q")], {}).json() == {"sql": "SELECT 1"}
    assert llm.complete("s", [], {}).text == "raw text"
    with pytest.raises(LLMError):
        llm.complete("s", [], {})
    with pytest.raises(LLMError):
        llm.complete("s", [], {})
    assert len(llm.calls) == 4
    assert llm.calls[0].messages[0].text == "q"


def test_fake_llm_callable():
    llm = FakeLLM(lambda system, messages, schema: {"echo": messages[-1].text})
    assert llm.complete("s", [Message("user", "hi")], {}).json() == {"echo": "hi"}


# --------------------------------------------------------------------------- #
# GeminiClient (sahte SDK istemcisiyle)
# --------------------------------------------------------------------------- #
class _FakeModels:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def generate_content(self, *, model, contents, config):
        self.requests.append((model, contents, config))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _ok(text='{"ok": true}', prompt=1000, out=100, thoughts=50):
    meta = SimpleNamespace(prompt_token_count=prompt, candidates_token_count=out, thoughts_token_count=thoughts)
    return SimpleNamespace(text=text, usage_metadata=meta)


def _client(outcomes, **kw):
    models = _FakeModels(outcomes)
    sleeps = []
    opts = {"timeout_s": 60, "max_retries": 2, "temperature": 0.0, **kw}
    client = GeminiClient(
        "gemini-helium", client=SimpleNamespace(models=models), sleep=sleeps.append, **opts
    )
    return client, models, sleeps


def test_missing_api_key_error_is_clear(monkeypatch):
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    with pytest.raises(LLMConfigError, match=API_KEY_ENV):
        GeminiClient("gemini-helium", timeout_s=60, max_retries=2, temperature=0.0)


def test_complete_success_and_usage():
    client, models, _ = _client([_ok()])
    resp = client.complete("system prompt", [Message("user", "q")], {"type": "object"})
    assert resp.json() == {"ok": True}
    assert resp.usage.input_tokens == 1000
    assert resp.usage.thinking_tokens == 50
    assert resp.usage.cost_usd == pytest.approx((1000 * 1.5 + 150 * 7.5) / 1e6)
    _, contents, config = models.requests[0]
    assert config.system_instruction == "system prompt"
    assert config.response_mime_type == "application/json"
    assert contents[0].role == "user"


def test_default_thinking_level_is_not_sent():
    client, models, _ = _client([_ok()])
    client.complete("s", [Message("user", "q")], {})
    assert models.requests[0][2].thinking_config is None


def test_thinking_level_is_sent():
    client, models, _ = _client([_ok()], thinking_level="low")
    client.complete("s", [Message("user", "q")], {})
    assert models.requests[0][2].thinking_config.thinking_level.value == "LOW"


def test_retries_transient_errors_then_succeeds():
    outcomes = [errors.ServerError(503, {"error": {"message": "overloaded"}}), TimeoutError(), _ok()]
    client, models, sleeps = _client(outcomes)
    client.complete("s", [Message("user", "q")], {})
    assert len(models.requests) == 3
    assert sleeps == [1, 2]


def test_retry_limit_is_respected():
    outcomes = [errors.ClientError(429, {"error": {"message": "rate"}})] * 5
    client, models, _ = _client(outcomes, max_retries=2)
    with pytest.raises(LLMError):
        client.complete("s", [], {})
    assert len(models.requests) == 3


def test_non_retryable_error_fails_fast():
    client, models, sleeps = _client([errors.ClientError(400, {"error": {"message": "bad request"}})])
    with pytest.raises(LLMError):
        client.complete("s", [], {})
    assert len(models.requests) == 1
    assert sleeps == []


def test_error_message_never_contains_api_key():
    leak = errors.ClientError(403, {"error": {"message": f"key {SECRET} is invalid"}})
    client = GeminiClient(
        "gemini-helium", api_key=SECRET, timeout_s=60, max_retries=2, temperature=0.0,
        client=SimpleNamespace(models=_FakeModels([leak])), sleep=lambda _: None,
    )
    with pytest.raises(LLMError) as exc:
        client.complete("s", [], {})
    assert SECRET not in str(exc.value)
    assert exc.value.__cause__ is None


def test_empty_response_is_error():
    client, _, _ = _client([_ok(text="")])
    with pytest.raises(LLMError):
        client.complete("s", [], {})


def test_estimate_cost_unknown_model():
    assert estimate_cost("unknown-model", 10, 10) is None
    assert estimate_cost("gemini-3.5-flash-lite", 1_000_000, 0) == pytest.approx(0.30)


def test_schema_is_passed_through():
    schema = {"type": "object", "properties": {"sql": {"type": "string"}}}
    client, models, _ = _client([_ok(json.dumps({"sql": "SELECT 1"}))])
    client.complete("s", [], schema)
    assert models.requests[0][2].response_json_schema == schema
