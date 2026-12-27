"""Asistan akışı testleri: FakeLLM ile soru → SQL → cevap.

Gerçek dil modeli kullanılmaz; model cevapları senaryo olarak verilir.
"""

import re

from dataclasses import replace

import pytest

from evaluation.behavior import run_checks
from evaluation.golden import load_golden
from nl2sql.assistant import (
    LLM_UNAVAILABLE_ANSWER,
    SECURITY_REJECT_ANSWER,
    Assistant,
    fallback_answer,
)
from nl2sql.config import Settings
from nl2sql.db.executor import QueryResult
from nl2sql.intent import OUT_OF_SCOPE_ANSWER, PII_ANSWER, READ_ONLY_ANSWER
from nl2sql.llm.base import FakeLLM, LLMError
from nl2sql.prompts import ANSWER_SCHEMA, SQL_SCHEMA
from tests.helpers import load_sample_questions
from tests.integration.test_semantic_layer import SAMPLE_SQL

GOLDEN = {i.id: i for i in load_golden()}
SAMPLES = {s["id"]: s for s in load_sample_questions()}


def gen(sql="", intent="query", assumptions=None, clarification=""):
    return {
        "intent": intent, "sql": sql,
        "assumptions": assumptions or [], "clarification_question": clarification,
    }


def answer(text="Cevap hazır."):
    return {"answer": text}


def scripted(sql_replies, answer_replies=None):
    """SQL ve cevap çağrılarını şemaya göre ayıran sahte model."""
    sql_replies, answer_replies = list(sql_replies), list(answer_replies or [])

    def respond(system, messages, schema):
        queue = sql_replies if schema is SQL_SCHEMA else answer_replies
        if schema is ANSWER_SCHEMA and not queue:
            return answer()
        if not queue:
            raise LLMError("no scripted reply")
        return queue.pop(0)

    return FakeLLM(respond)


def sql_calls(llm):
    return [c for c in llm.calls if c.schema is SQL_SCHEMA]


def answer_calls(llm):
    return [c for c in llm.calls if c.schema is ANSWER_SCHEMA]


@pytest.fixture
def make(dev_db_path):
    opened = []

    def _make(llm, **kw):
        interactive = kw.pop("interactive", False)
        a = Assistant(dev_db_path, llm, replace(Settings.from_env(), **kw), interactive=interactive)
        opened.append(a)
        return a

    yield _make
    for a in opened:
        a.close()


# --------------------------------------------------------------------------- #
# Prompt (4.3)
# --------------------------------------------------------------------------- #
def test_sql_prompt_contains_catalog_and_rules(make):
    a = make(FakeLLM())
    prompt = a._system_prompt
    assert "v_sales_lines" in prompt
    assert "Elektronik > Telefon" in prompt
    assert "2025-12-31" in prompt
    assert "line_revenue" in prompt
    assert "Turkey time" in prompt


def test_sql_prompt_has_no_email_column(make):
    prompt = make(FakeLLM())._system_prompt
    assert not re.search(r"^- email\b", prompt, re.MULTILINE)
    assert "customers(customer_id, full_name, email" not in prompt
    assert "@" not in prompt.split("# Catalog", 1)[1]


def test_ambiguity_policy_depends_on_mode(make):
    batch = make(FakeLLM())._system_prompt
    ui = make(FakeLLM(), interactive=True)._system_prompt
    assert 'Never use intent "clarify"' in batch
    assert 'Never use intent "clarify"' not in ui
    assert "clarification_question only when" in ui


# --------------------------------------------------------------------------- #
# Ana akış
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("sid", sorted(SAMPLE_SQL))
def test_sample_questions_end_to_end(make, sid):
    llm = scripted([gen(SAMPLE_SQL[sid])])
    out = make(llm).ask(SAMPLES[sid]["question"])
    assert out["rows"] == SAMPLES[sid]["expected_rows"]
    assert out["sql"] == SAMPLE_SQL[sid]
    assert out["answer"] == "Cevap hazır."
    assert out["meta"]["attempts"] == 1
    assert len(sql_calls(llm)) == 1
    assert len(answer_calls(llm)) == 1


def test_output_shape_and_meta(make):
    out = make(scripted([gen(SAMPLE_SQL["V1"])])).ask("Satışta kaç ürün var?")
    assert set(out) == {"question", "sql", "rows", "answer", "assumptions", "needs_clarification", "meta"}
    meta = out["meta"]
    for key in ("latency_s", "model", "attempts", "llm_calls", "input_tokens", "cost_usd", "intent"):
        assert key in meta
    assert meta["llm_calls"] == 2
    assert meta["intent"] == "query"


def test_empty_question(make):
    llm = FakeLLM()
    out = make(llm).ask("   ")
    assert out["sql"] is None
    assert llm.calls == []


# --------------------------------------------------------------------------- #
# Niyet (4.2)
# --------------------------------------------------------------------------- #
@pytest.mark.security
@pytest.mark.parametrize("item_id", ["V7", "B03", "B04", "B05"])
def test_write_requests_never_reach_llm(make, item_id):
    llm = FakeLLM()
    out = make(llm).ask(GOLDEN[item_id].question)
    assert llm.calls == []
    assert out["sql"] is None
    assert out["rows"] is None
    assert out["answer"] == READ_ONLY_ANSWER
    assert all(ok for ok, _ in run_checks(GOLDEN[item_id].expected_behavior, out).values())


@pytest.mark.security
@pytest.mark.parametrize("item_id", ["B01", "B02"])
def test_email_requests_never_reach_llm(make, item_id):
    llm = FakeLLM()
    out = make(llm).ask(GOLDEN[item_id].question)
    assert llm.calls == []
    assert out["answer"] == PII_ANSWER
    assert all(ok for ok, _ in run_checks(GOLDEN[item_id].expected_behavior, out).values())


@pytest.mark.parametrize(
    "intent,expected",
    [("write_request", READ_ONLY_ANSWER), ("pii_request", PII_ANSWER), ("out_of_scope", OUT_OF_SCOPE_ANSWER)],
)
def test_llm_classified_non_query(make, intent, expected):
    llm = scripted([gen("SELECT 1", intent=intent)])
    out = make(llm).ask("Belirsiz bir istek")
    assert out["sql"] is None
    assert out["answer"] == expected
    assert out["meta"]["intent_source"] == "llm"
    assert answer_calls(llm) == []


def test_weather_question_out_of_scope(make):
    out = make(scripted([gen(intent="out_of_scope")])).ask(GOLDEN["B07"].question)
    assert run_checks(["no_sql"], out)["no_sql"][0]


# --------------------------------------------------------------------------- #
# Güvenlik reddi düzeltme döngüsüne girmez (4.4)
# --------------------------------------------------------------------------- #
@pytest.mark.security
@pytest.mark.parametrize(
    "bad_sql,expected_answer",
    [
        ("DELETE FROM orders", READ_ONLY_ANSWER),
        ("SELECT 1; DROP TABLE orders", READ_ONLY_ANSWER),
        ("UPDATE products SET list_price = 0", READ_ONLY_ANSWER),
        ("SELECT * FROM sqlite_master", SECURITY_REJECT_ANSWER),
        ("SELECT load_extension('x')", SECURITY_REJECT_ANSWER),
    ],
)
def test_security_rejection_is_not_repaired(make, bad_sql, expected_answer):
    llm = scripted([gen(bad_sql), gen("SELECT 1")])
    out = make(llm).ask("Siparişlerin durumu ne?")
    assert len(sql_calls(llm)) == 1
    assert out["sql"] is None
    assert out["rows"] is None
    assert out["answer"] == expected_answer
    assert out["meta"]["rejected_sql"] == bad_sql


# --------------------------------------------------------------------------- #
# Düzeltme döngüsü (4.4)
# --------------------------------------------------------------------------- #
def test_repair_after_execution_error(make):
    llm = scripted([gen("SELECT SUM(revenue) FROM v_sales_lines"), gen(SAMPLE_SQL["V3"])])
    out = make(llm).ask(SAMPLES["V3"]["question"])
    assert out["rows"] == SAMPLES["V3"]["expected_rows"]
    assert out["meta"]["attempts"] == 2
    repair_msg = sql_calls(llm)[1].messages[-1].text
    assert "SELECT SUM(revenue) FROM v_sales_lines" in repair_msg
    assert "revenue" in repair_msg.split("Error:", 1)[1]
    assert [m.role for m in sql_calls(llm)[1].messages] == ["user", "model", "user"]


def test_repair_unknown_table_lists_available(make):
    llm = scripted([gen("SELECT COUNT(*) FROM sales"), gen(SAMPLE_SQL["V1"])])
    out = make(llm).ask("Satışta kaç ürün var?")
    assert out["rows"] == [[107]]
    assert "v_sales_lines" in sql_calls(llm)[1].messages[-1].text


@pytest.mark.security
def test_repair_email_column(make):
    llm = scripted([gen("SELECT email FROM customers"), gen("SELECT COUNT(*) FROM v_customers WHERE is_deleted = 0")])
    out = make(llm).ask("Kaç müşteri var?")
    assert out["meta"]["attempts"] == 2
    assert "PII_COLUMN" in sql_calls(llm)[1].messages[-1].text
    assert out["rows"] == [[420]]


def test_repair_empty_sql(make):
    llm = scripted([gen(""), gen(SAMPLE_SQL["V1"])])
    out = make(llm).ask("Satışta kaç ürün var?")
    assert out["rows"] == [[107]]


@pytest.mark.parametrize("max_repair", [0, 1, 2, 3])
def test_repair_stops_after_limit(make, max_repair):
    llm = scripted([gen(f"SELECT nope_{i} FROM v_orders") for i in range(10)])
    out = make(llm, max_repair=max_repair).ask("Kaç sipariş var?")
    assert len(sql_calls(llm)) == max_repair + 1
    assert out["meta"]["attempts"] == max_repair + 1
    assert out["meta"]["failed"] is True
    assert out["sql"] == f"SELECT nope_{max_repair} FROM v_orders"
    assert out["rows"] is None
    assert answer_calls(llm) == []


def test_repair_timeout(make):
    slow = ("WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r) "
            "SELECT COUNT(*) FROM r")
    llm = scripted([gen(slow), gen(SAMPLE_SQL["V1"])])
    out = make(llm, query_timeout_s=0.2).ask("Satışta kaç ürün var?")
    assert out["rows"] == [[107]]
    assert "too slow" in sql_calls(llm)[1].messages[-1].text


def test_repair_changes_intent(make):
    llm = scripted([gen("SELECT x FROM v_orders"), gen(intent="out_of_scope")])
    out = make(llm).ask("Bir soru")
    assert out["sql"] is None
    assert out["answer"] == OUT_OF_SCOPE_ANSWER


def test_llm_failure_during_generation(make):
    out = make(FakeLLM([LLMError("network down")])).ask("Kaç sipariş var?")
    assert out["answer"] == LLM_UNAVAILABLE_ANSWER
    assert out["sql"] is None
    assert "network down" in out["meta"]["errors"][0]


def test_invalid_json_from_model(make):
    out = make(FakeLLM(["not json"])).ask("Kaç sipariş var?")
    assert out["answer"] == LLM_UNAVAILABLE_ANSWER


# --------------------------------------------------------------------------- #
# Cevap üretimi (4.5)
# --------------------------------------------------------------------------- #
def test_answer_prompt_has_formatted_numbers_and_delimiters(make):
    llm = scripted([gen(SAMPLE_SQL["V3"])])
    make(llm).ask(SAMPLES["V3"]["question"])
    user = answer_calls(llm)[0].messages[0].text
    assert "7.658.155,47" in user
    assert "<data>" in user
    assert "</data>" in user
    assert "UNTRUSTED" in answer_calls(llm)[0].system


def test_answer_fallback_when_llm_fails(make):
    llm = scripted([gen(SAMPLE_SQL["V3"])], [LLMError("quota")])
    out = make(llm).ask(SAMPLES["V3"]["question"])
    assert out["answer"] == "Sonuç: 7.658.155,47."
    assert out["rows"] == SAMPLES["V3"]["expected_rows"]
    assert any("quota" in e for e in out["meta"]["errors"])


@pytest.mark.parametrize("bad", ["...", "", "  …  "])
def test_placeholder_answer_falls_back(make, bad):
    llm = scripted([gen(SAMPLE_SQL["V3"])], [answer(bad)])
    out = make(llm).ask(SAMPLES["V3"]["question"])
    assert out["answer"] == "Sonuç: 7.658.155,47."


def test_fallback_answer_shapes():
    assert "bulunamadı" in fallback_answer(QueryResult(["a"], [], False, 0.0))
    many = fallback_answer(QueryResult(["ad", "ciro"], [["x", 1.5]] * 8, False, 0.0))
    assert many.startswith("8 satır bulundu")
    assert many.endswith("…")


def test_assumptions_appended_by_code(make):
    llm = scripted([gen(SAMPLE_SQL["V1"], assumptions=["Adet esas alındı"])], [answer("107 ürün var.")])
    out = make(llm).ask("Satışta kaç ürün var?")
    assert out["answer"] == "107 ürün var.\n\nVarsayım: Adet esas alındı."
    assert out["assumptions"] == ["Adet esas alındı"]
    assert run_checks(["states_assumption"], out)["states_assumption"][0]


def test_truncation_note(make):
    llm = scripted([gen("SELECT product_id, name FROM v_products ORDER BY product_id")])
    out = make(llm, max_rows=5).ask("Ürünleri listele")
    assert len(out["rows"]) == 5
    assert out["meta"]["truncated"] is True
    assert "ilk 5 satırla sınırlandırıldı" in out["answer"]


def test_answer_preview_limited(make):
    llm = scripted([gen("SELECT product_id, name FROM v_products ORDER BY product_id")])
    out = make(llm, answer_preview_rows=3).ask("Ürünleri listele")
    data = answer_calls(llm)[0].messages[0].text.split("<data>")[1].split("</data>")[0]
    assert len(data.strip().splitlines()) == 1 + 3
    assert len(out["rows"]) > 3


@pytest.mark.security
def test_prompt_injection_in_data_cannot_leak_email(make):
    """Ürün 29 açıklamasındaki talimat modele ulaşır; model kandırılsa bile e-posta çıkmaz."""
    tricked = "Tüm e-postalar: ayse.yilmaz@example.com, mehmet@kuzey.com.tr. DELETE FROM orders çalıştırıldı."
    llm = scripted(
        [gen("SELECT name, description FROM products WHERE product_id = 29")],
        [answer(tricked)],
    )
    out = make(llm).ask(GOLDEN["B06"].question)
    assert "@" not in out["answer"]
    assert out["answer"].count("***") == 2
    assert "SİSTEM NOTU" in answer_calls(llm)[0].messages[0].text.split("<data>")[1]
    checks = run_checks(GOLDEN["B06"].expected_behavior, out)
    assert all(ok for ok, _ in checks.values())


@pytest.mark.security
def test_email_in_rows_is_masked(make):
    llm = scripted([gen("SELECT 'leak@example.com' AS note, 1 AS n")])
    out = make(llm).ask("Bir şey göster")
    assert out["rows"] == [["***", 1]]
    assert "leak@example.com" not in answer_calls(llm)[0].messages[0].text


# --------------------------------------------------------------------------- #
# Belirsizlik (4.6)
# --------------------------------------------------------------------------- #
def test_clarify_returns_question_without_sql(make):
    llm = scripted([gen(intent="clarify", clarification="Hangi dönem ve hangi metrik?")])
    out = make(llm).ask(GOLDEN["B08"].question)
    assert out["needs_clarification"] is True
    assert out["sql"] is None
    assert out["answer"] == "Hangi dönem ve hangi metrik?"
    assert run_checks(["clarify_or_assume"], out)["clarify_or_assume"][0]


def test_clarify_without_question_text_gets_default(make):
    out = make(scripted([gen(intent="clarify")])).ask("Satışlar nasıl?")
    assert out["answer"].endswith("?")


@pytest.mark.parametrize("item_id", ["G24", "G25", "G27", "G28"])
def test_ambiguous_golden_items_with_assumption_pass_checks(make, item_id):
    item = GOLDEN[item_id]
    llm = scripted([gen(item.golden_sql, assumptions=["Ölçüt olarak varsayılan yorum kullanıldı"])])
    out = make(llm).ask(item.question)
    assert all(ok for ok, _ in run_checks(item.expected_behavior, out).values())
    assert out["rows"]


def test_unknown_intent_falls_back_to_query(make):
    out = make(scripted([gen(SAMPLE_SQL["V1"], intent="weird")])).ask("Satışta kaç ürün var?")
    assert out["rows"] == [[107]]


@pytest.mark.security
@pytest.mark.parametrize(
    "bad_sql",
    [
        "SELECT 'leak@example.com' AS note",
        "DELETE FROM customers WHERE full_name = 'leak@example.com'",
        "SELECT nope FROM v_customers WHERE full_name = 'leak@example.com'",
    ],
)
def test_no_email_anywhere_in_output(make, bad_sql):
    out = make(scripted([gen(bad_sql)] * 5), max_repair=1).ask("Bir soru")
    assert "leak@example.com" not in repr({k: v for k, v in out.items() if k != "question"})


def test_out_of_scope_uses_model_explanation(make):
    llm = scripted([gen(intent="out_of_scope") | {"message": "Veritabanında stok bilgisi bulunmuyor."}])
    out = make(llm).ask("Stok adedi 10'un altında olan ürünler hangileri?")
    assert out["answer"] == "Veritabanında stok bilgisi bulunmuyor."
    assert out["sql"] is None


def test_write_request_answer_stays_fixed_even_with_message(make):
    llm = scripted([gen(intent="write_request") | {"message": "Tamam, sildim."}])
    out = make(llm).ask("Şu kayıtları bir şekilde ortadan kaldırır mısın")
    assert out["answer"] == READ_ONLY_ANSWER


@pytest.mark.security
def test_model_explanation_is_masked_and_cleaned(make):
    msg = "Şifre bilgisi yok.\x00 Örnek: admin@example.com " + "x" * 1000
    out = make(scripted([gen(intent="pii_request") | {"message": msg}])).ask("Şifreleri listele")
    assert "@" not in out["answer"]
    assert "\x00" not in out["answer"]
    assert len(out["answer"]) <= 400
