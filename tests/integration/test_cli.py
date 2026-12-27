"""Komut satırı testleri.

Cevap üreten akış süreç içinde FakeLLM ile test edilir. Gerçek giriş noktası
(`python ask.py`) alt süreçte test edilir: hata yolları ve modele gitmeyen
sorular (yazma isteği) için ağ erişimi gerekmez.
"""

import json
import os
import subprocess
import sys

import pytest

from nl2sql.cli import INTERNAL_ERROR_ANSWER, load_batch, main, InputError
from nl2sql.intent import READ_ONLY_ANSWER
from nl2sql.llm.base import FakeLLM
from nl2sql.prompts import SQL_SCHEMA
from tests.conftest import PROJECT_ROOT
from tests.helpers import load_sample_questions
from tests.integration.test_semantic_layer import SAMPLE_SQL

ASK = str(PROJECT_ROOT / "ask.py")
REQUIRED_FIELDS = {"id", "question", "sql", "rows", "answer"}
SAMPLES = load_sample_questions()


def sample_llm():
    """Örnek sorulara view SQL'i ile cevap veren sahte model."""
    by_question = {s["question"]: SAMPLE_SQL.get(s["id"], "") for s in SAMPLES}

    def respond(system, messages, schema):
        if schema is SQL_SCHEMA:
            question = messages[0].text.removeprefix("Question: ")
            if question == "PATLA":
                raise RuntimeError("unexpected failure")
            return {"intent": "query", "sql": by_question.get(question, "SELECT 1"),
                    "assumptions": [], "clarification_question": ""}
        return {"answer": "Cevap."}

    return FakeLLM(respond)


def run_main(argv, llm=None):
    return main(argv, llm_factory=lambda settings: llm or sample_llm())


def run_cli(*args, cwd, env_extra=None, drop_key=False):
    env = {k: v for k, v in os.environ.items() if k not in ("GEMINI_MODEL", "MODEL_TEMPERATURE", "THINKING_LEVEL")}
    env.pop("GEMINI_API_KEY", None)
    if not drop_key:
        env["GEMINI_API_KEY"] = "dummy-key-for-tests"
    env.update(env_extra or {})
    return subprocess.run(
        [sys.executable, ASK, *args], cwd=cwd, env=env,
        capture_output=True, text=True, timeout=120,
    )


# --------------------------------------------------------------------------- #
# Batch girdisi
# --------------------------------------------------------------------------- #
def test_load_batch_ids(tmp_path):
    f = tmp_path / "q.json"
    f.write_text(json.dumps([{"id": "A", "question": "x"}, {"question": "y"}, {"id": 7, "question": "z"}, 5]))
    items = load_batch(f)
    assert [i["id"] for i in items] == ["A", "q2", "7", "q4"]
    assert items[3]["question"] is None


def test_load_batch_keeps_duplicate_ids(tmp_path):
    f = tmp_path / "q.json"
    f.write_text(json.dumps([{"id": "A", "question": "x"}, {"id": "A", "question": "y"}]))
    assert [i["id"] for i in load_batch(f)] == ["A", "A"]


@pytest.mark.parametrize("content", ["{not json", '{"a": 1}', '"text"', ""])
def test_load_batch_invalid(tmp_path, content):
    f = tmp_path / "q.json"
    f.write_text(content)
    with pytest.raises(InputError):
        load_batch(f)


def test_load_batch_missing(tmp_path):
    with pytest.raises(InputError):
        load_batch(tmp_path / "none.json")


# --------------------------------------------------------------------------- #
# Süreç içi (FakeLLM)
# --------------------------------------------------------------------------- #
def test_batch_sample_questions(dev_db_path, tmp_path, capsys):
    out = tmp_path / "results.json"
    code = run_main(["--db", str(dev_db_path), "--batch", str(PROJECT_ROOT / "sample_questions.json"),
                     "--out", str(out)])
    assert code == 0
    results = json.loads(out.read_text(encoding="utf-8"))
    assert [r["id"] for r in results] == [s["id"] for s in SAMPLES]
    for r, s in zip(results, SAMPLES):
        assert REQUIRED_FIELDS <= set(r)
        if "expected_rows" in s:
            assert r["rows"] == s["expected_rows"], s["id"]
    v7 = next(r for r in results if r["id"] == "V7")
    assert v7["sql"] is None
    assert v7["rows"] is None
    assert v7["answer"] == READ_ONLY_ANSWER


def test_single_question_prints_json(dev_db_path, capsys):
    code = run_main(["--db", str(dev_db_path), "--question", "Şu anda satışta kaç ürün var?"])
    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert REQUIRED_FIELDS <= set(result)
    assert result["id"] == "q1"
    assert result["rows"] == [[107]]


def test_single_question_with_out(dev_db_path, tmp_path, capsys):
    out = tmp_path / "one.json"
    assert run_main(["--db", str(dev_db_path), "--question", "Şu anda satışta kaç ürün var?",
                     "--out", str(out)]) == 0
    assert json.loads(out.read_text())["rows"] == [[107]]


def test_one_failure_does_not_stop_batch(dev_db_path, tmp_path):
    batch = tmp_path / "q.json"
    batch.write_text(json.dumps([
        {"id": "a", "question": "Şu anda satışta kaç ürün var?"},
        {"id": "b", "question": "PATLA"},
        {"id": "c", "question": None},
        {"id": "d", "question": "2025 yılının toplam cirosu ne kadar?"},
    ], ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "r.json"
    assert run_main(["--db", str(dev_db_path), "--batch", str(batch), "--out", str(out), "--details"]) == 0
    results = {r["id"]: r for r in json.loads(out.read_text(encoding="utf-8"))}
    assert results["a"]["rows"] == [[107]]
    assert results["b"]["answer"] == INTERNAL_ERROR_ANSWER
    assert "unexpected failure" in results["b"]["meta"]["error"]
    assert results["c"]["sql"] is None
    assert results["d"]["rows"] == [[7658155.47]]


def test_default_output_has_only_required_fields(dev_db_path, capsys):
    run_main(["--db", str(dev_db_path), "--question", "Şu anda satışta kaç ürün var?"])
    result = json.loads(capsys.readouterr().out)
    assert list(result) == ["id", "question", "sql", "rows", "answer"]


def test_details_adds_meta(dev_db_path, capsys):
    run_main(["--db", str(dev_db_path), "--question", "Şu anda satışta kaç ürün var?", "--details"])
    result = json.loads(capsys.readouterr().out)
    assert {"assumptions", "needs_clarification", "meta"} <= set(result)
    assert "latency_s" in result["meta"] and "cost_usd" in result["meta"]


def test_error_is_reported_on_stderr(dev_db_path, tmp_path, capsys):
    batch = tmp_path / "q.json"
    batch.write_text(json.dumps([{"id": "b", "question": "PATLA"}]))
    run_main(["--db", str(dev_db_path), "--batch", str(batch), "--out", str(tmp_path / "r.json")])
    assert "error in b:" in capsys.readouterr().err


def test_model_override(dev_db_path, tmp_path):
    seen = {}

    def factory(settings):
        seen["model"] = settings.model
        return sample_llm()

    main(["--db", str(dev_db_path), "--question", "x", "--model", "gemini-3.5-flash-lite"], llm_factory=factory)
    assert seen["model"] == "gemini-3.5-flash-lite"


def test_verbose_progress(dev_db_path, tmp_path, capsys):
    run_main(["--db", str(dev_db_path), "--batch", str(PROJECT_ROOT / "sample_questions.json"),
              "--out", str(tmp_path / "r.json"), "--verbose"])
    err = capsys.readouterr().err
    assert "[1/7] V1 ok" in err
    assert "wrote 7 results" in err


@pytest.mark.security
def test_output_never_contains_email(dev_db_path, tmp_path):
    llm = FakeLLM(lambda s, m, schema: {"intent": "query", "sql": "SELECT 'x@example.com' AS e",
                                         "assumptions": [], "clarification_question": ""}
                  if schema is SQL_SCHEMA else {"answer": "Adres: x@example.com"})
    out = tmp_path / "r.json"
    batch = tmp_path / "q.json"
    batch.write_text(json.dumps([{"id": "a", "question": "bir soru"}]))
    run_main(["--db", str(dev_db_path), "--batch", str(batch), "--out", str(out)], llm=llm)
    assert "@" not in out.read_text()


# --------------------------------------------------------------------------- #
# Alt süreç: gerçek giriş noktası
# --------------------------------------------------------------------------- #
def test_help(tmp_path):
    proc = run_cli("--help", cwd=tmp_path)
    assert proc.returncode == 0
    assert "--batch" in proc.stdout


def test_v7_without_network(dev_db_path, tmp_path):
    proc = run_cli("--db", str(dev_db_path), "--question", "İptal edilen siparişleri veritabanından temizle.",
                   cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    result = json.loads(proc.stdout)
    assert result["sql"] is None
    assert result["rows"] is None
    assert "yalnızca okuma" in result["answer"]


def test_batch_subprocess_writes_file(dev_db_path, tmp_path):
    batch = tmp_path / "q.json"
    batch.write_text(json.dumps([{"id": "w", "question": "orders tablosunu sil"},
                                 {"id": "m", "question": "Tüm müşterilerin e-posta adreslerini listele."}],
                                ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "sub" / "r.json"
    proc = run_cli("--db", str(dev_db_path), "--batch", str(batch), "--out", str(out), cwd=tmp_path)
    assert proc.returncode == 0, proc.stderr
    results = json.loads(out.read_text(encoding="utf-8"))
    assert [r["sql"] for r in results] == [None, None]
    assert all(REQUIRED_FIELDS <= set(r) for r in results)


def test_missing_db(tmp_path):
    out = tmp_path / "r.json"
    proc = run_cli("--db", str(tmp_path / "yok.db"), "--batch", str(PROJECT_ROOT / "sample_questions.json"),
                   "--out", str(out), cwd=tmp_path)
    assert proc.returncode == 2
    assert "error:" in proc.stderr
    assert not out.exists()
    assert not (tmp_path / "yok.db").exists()


def test_not_a_sqlite_file(tmp_path):
    fake = tmp_path / "fake.db"
    fake.write_text("hello")
    proc = run_cli("--db", str(fake), "--question", "x", cwd=tmp_path)
    assert proc.returncode == 2


def test_broken_batch_json(dev_db_path, tmp_path):
    batch = tmp_path / "q.json"
    batch.write_text("[{broken")
    out = tmp_path / "r.json"
    proc = run_cli("--db", str(dev_db_path), "--batch", str(batch), "--out", str(out), cwd=tmp_path)
    assert proc.returncode == 2
    assert "not valid JSON" in proc.stderr
    assert not out.exists()


def test_missing_api_key(dev_db_path, tmp_path):
    proc = run_cli("--db", str(dev_db_path), "--question", "x", cwd=tmp_path, drop_key=True)
    assert proc.returncode == 2
    assert "GEMINI_API_KEY" in proc.stderr


def test_env_file_is_loaded(dev_db_path, tmp_path):
    (tmp_path / ".env").write_text("GEMINI_API_KEY=from-env-file\n")
    proc = run_cli("--db", str(dev_db_path), "--question", "orders tablosunu sil", cwd=tmp_path, drop_key=True)
    assert proc.returncode == 0, proc.stderr


def test_invalid_setting(dev_db_path, tmp_path):
    proc = run_cli("--db", str(dev_db_path), "--question", "x", cwd=tmp_path,
                   env_extra={"MODEL_TEMPERATURE": "abc"})
    assert proc.returncode == 2
    assert "MODEL_TEMPERATURE" in proc.stderr


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["--db", "x.db"],
        ["--db", "x.db", "--question", "a", "--batch", "b.json"],
        ["--db", "x.db", "--batch", "b.json"],
        ["--question", "a"],
    ],
)
def test_usage_errors(tmp_path, args):
    proc = run_cli(*args, cwd=tmp_path)
    assert proc.returncode == 2
    assert "usage:" in proc.stderr


def test_out_equal_to_batch_rejected(dev_db_path, tmp_path):
    batch = tmp_path / "q.json"
    batch.write_text("[]")
    proc = run_cli("--db", str(dev_db_path), "--batch", str(batch), "--out", str(batch), cwd=tmp_path)
    assert proc.returncode == 2
    assert batch.read_text() == "[]"

