"""Ayarların ortam değişkenlerinden okunması."""

import pytest

from nl2sql.config import DEFAULTS_FILE, MAX_ROWS, QUERY_TIMEOUT_S, ConfigError, Settings
from nl2sql.env import read_env_file

ENV_VARS = ("GEMINI_MODEL", "MODEL_TEMPERATURE", "THINKING_LEVEL")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_values_come_from_defaults_file():
    s = Settings.from_env()
    assert (s.model, s.temperature, s.thinking_level) == ("gemini-helium", 0.0, "default")


def test_limits_are_constants():
    s = Settings.from_env()
    assert s.query_timeout_s == QUERY_TIMEOUT_S == 5.0
    assert s.max_rows == MAX_ROWS == 1000


def test_env_override(monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "gemini-3.8-flash")
    monkeypatch.setenv("MODEL_TEMPERATURE", "0.5")
    monkeypatch.setenv("THINKING_LEVEL", "LOW")
    s = Settings.from_env()
    assert (s.model, s.temperature, s.thinking_level) == ("gemini-3.8-flash", 0.5, "low")


def test_empty_env_uses_defaults_file(monkeypatch):
    monkeypatch.setenv("MODEL_TEMPERATURE", "  ")
    assert Settings.from_env().temperature == 0.0


@pytest.mark.parametrize(
    "name,value",
    [
        ("MODEL_TEMPERATURE", "abc"),
        ("MODEL_TEMPERATURE", "-1"),
        ("MODEL_TEMPERATURE", "3"),
        ("THINKING_LEVEL", "turbo"),
    ],
)
def test_invalid_env_rejected(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError, match=name):
        Settings.from_env()


def test_defaults_file_lists_every_setting():
    defaults = read_env_file(DEFAULTS_FILE)
    assert set(defaults) == {"GEMINI_API_KEY", *ENV_VARS}
    for name in ENV_VARS:
        assert defaults[name], name


def test_missing_setting_is_a_clear_error(tmp_path):
    empty = tmp_path / "defaults.env"
    empty.write_text("")
    with pytest.raises(ConfigError, match="MODEL_TEMPERATURE"):
        Settings.from_env(defaults_file=empty)


def test_env_overrides_defaults_file(monkeypatch, tmp_path):
    custom = tmp_path / "defaults.env"
    custom.write_text(DEFAULTS_FILE.read_text().replace("GEMINI_MODEL=gemini-helium", "GEMINI_MODEL=from-file"))
    assert Settings.from_env(defaults_file=custom).model == "from-file"
    monkeypatch.setenv("GEMINI_MODEL", "from-env")
    assert Settings.from_env(defaults_file=custom).model == "from-env"
