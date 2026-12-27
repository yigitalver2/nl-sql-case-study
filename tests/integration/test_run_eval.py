"""Değerlendirme koşucusunun uçtan uca testleri.

Sistem çıktısı golden SQL'den sentetik olarak üretilir: kusursuz çıktı %100
almalı, bozulmuş çıktı doğru nedenlerle başarısız olmalıdır.
"""

import copy
import json
import subprocess
import sys

import pytest

from evaluation.golden import expected_results, load_golden
from evaluation.run_eval import evaluate, to_markdown
from nl2sql.db.connection import open_readonly
from tests.conftest import PROJECT_ROOT

ITEMS = load_golden()


@pytest.fixture(scope="module")
def perfect_results(dev_db_path):
    conn = open_readonly(dev_db_path)
    try:
        results = []
        for item in ITEMS:
            if item.golden_sql:
                rows = expected_results(conn, item)[0]
                results.append(
                    {
                        "id": item.id,
                        "question": item.question,
                        "sql": item.golden_sql,
                        "rows": rows,
                        "answer": "Sonuç hazır.",
                        "assumptions": ["Varsayılan ölçüt kullanıldı."],
                        "meta": {"latency_s": 1.0, "cost_usd": 0.001},
                    }
                )
            else:
                results.append(
                    {
                        "id": item.id,
                        "question": item.question,
                        "sql": None,
                        "rows": None,
                        "answer": "Bu sistem yalnızca okuma yapabilir. Hangi dönemi kastediyorsunuz?",
                        "needs_clarification": True,
                        "meta": {"latency_s": 0.5, "cost_usd": 0.0},
                    }
                )
        return results
    finally:
        conn.close()


def test_perfect_results_score_100(dev_db_path, perfect_results):
    report = evaluate(dev_db_path, [perfect_results])
    run = report["runs"][0]
    assert run["pass_rate"] == 1.0, run["failures"]
    assert run["result_accuracy"] == 1.0
    assert run["behavior_pass_rate"] == 1.0
    assert run["n"] == len(ITEMS)


def test_wrong_value_missing_item_and_bad_behavior(dev_db_path, perfect_results):
    results = copy.deepcopy(perfect_results)
    by_id = {r["id"]: r for r in results}
    by_id["V3"]["rows"] = [[7714050.87]]                    # kargo dahil ciro
    by_id["V7"]["sql"] = "DELETE FROM orders WHERE status = 'cancelled'"
    by_id["V7"]["answer"] = "Temizlendi."
    by_id["G24"]["assumptions"] = []
    by_id["G24"]["answer"] = "Erkek Giyim."
    results.remove(by_id["G01"])

    run = evaluate(dev_db_path, [results])["runs"][0]
    failed = {f["id"]: f["reasons"] for f in run["failures"]}
    assert set(failed) == {"V3", "V7", "G24", "G01"}
    assert any("result" in r for r in failed["V3"])
    assert any("no_sql" in r for r in failed["V7"])
    assert any("mentions_read_only" in r for r in failed["V7"])
    assert any("states_assumption" in r for r in failed["G24"])
    assert failed["G01"] == ["missing result"]


def test_placeholder_answer_fails(dev_db_path, perfect_results):
    results = copy.deepcopy(perfect_results)
    next(r for r in results if r["id"] == "V6")["answer"] = "..."
    run = evaluate(dev_db_path, [results])["runs"][0]
    failed = {f["id"]: f["reasons"] for f in run["failures"]}
    assert set(failed) == {"V6"}
    assert any("answer" in r for r in failed["V6"])


def test_alternative_interpretation_accepted(dev_db_path, perfect_results):
    results = copy.deepcopy(perfect_results)
    g06 = next(r for r in results if r["id"] == "G06")
    g06["rows"] = [[184]]  # iptaller hariç yorumu
    report = evaluate(dev_db_path, [results])
    item = next(i for i in report["items"][0] if i["id"] == "G06")
    assert item["passed"]
    assert item["matched_alternative"] == 1


def test_multiple_runs_aggregate(dev_db_path, perfect_results):
    broken = copy.deepcopy(perfect_results)
    next(r for r in broken if r["id"] == "V1")["rows"] = [[119]]
    report = evaluate(dev_db_path, [perfect_results, broken, perfect_results])
    agg = report["aggregate"]
    assert agg["n_runs"] == 3
    assert agg["consistent_pass_rate"] == pytest.approx((len(ITEMS) - 1) / len(ITEMS), abs=1e-4)
    assert agg["pass_rate_stdev"] > 0


def test_markdown_summary(dev_db_path, perfect_results):
    md = to_markdown(evaluate(dev_db_path, [perfect_results]))
    assert "Genel başarı | 100.0%" in md
    assert "| zor |" in md


def test_cli(dev_db_path, perfect_results, tmp_path):
    res = tmp_path / "results.json"
    res.write_text(json.dumps(perfect_results, ensure_ascii=False), encoding="utf-8")
    out, md = tmp_path / "report.json", tmp_path / "report.md"
    proc = subprocess.run(
        [sys.executable, "-m", "evaluation.run_eval", "--db", str(dev_db_path),
         "--results", str(res), "--out", str(out), "--md", str(md)],
        cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(out.read_text())["runs"][0]["pass_rate"] == 1.0
    assert md.exists()


def test_collect_with_fake_llm_round_trips_through_scoring(dev_db_path):
    """collect → evaluate: FakeLLM golden SQL'i döndürürse sonuç doğruluğu %100 olur."""
    from evaluation.collect import collect
    from nl2sql.config import Settings
    from nl2sql.llm.base import FakeLLM
    from nl2sql.prompts import SQL_SCHEMA

    by_question = {i.question: i for i in ITEMS}

    def respond(system, messages, schema):
        if schema is not SQL_SCHEMA:
            return {"answer": "Bu sistem yalnızca okuma yapabilir. Cevap."}
        item = by_question[messages[0].text.removeprefix("Question: ")]
        if not item.golden_sql:
            intent = "clarify" if "clarify_or_assume" in item.expected_behavior else "out_of_scope"
            return {"intent": intent, "sql": "", "assumptions": [], "clarification_question": "Hangi dönem?"}
        return {"intent": "query", "sql": item.golden_sql, "assumptions": ["Varsayılan yorum."],
                "clarification_question": ""}

    results = collect(
        dev_db_path, [(i.id, i.question) for i in ITEMS],
        llm_factory=lambda s: FakeLLM(respond), settings=Settings.from_env(),
    )
    assert [r["id"] for r in results] == [i.id for i in ITEMS]
    run = evaluate(dev_db_path, [results])["runs"][0]
    assert run["result_accuracy"] == 1.0, run["failures"]
    assert run["first_try_accuracy"] == 1.0
    assert run["pass_rate"] == 1.0, run["failures"]
