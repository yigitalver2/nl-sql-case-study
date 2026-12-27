"""Web arayüzü testleri.

Uygulama Streamlit'in AppTest aracıyla gerçekten çalıştırılır; dil modeli yerine
FakeLLM kullanan bir asistan fabrikası session_state üzerinden verilir.
"""

import ast
import re
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from nl2sql.assistant import Assistant
from nl2sql.intent import PII_ANSWER, READ_ONLY_ANSWER
from nl2sql.llm.base import FakeLLM
from nl2sql.prompts import SQL_SCHEMA
from tests.conftest import PROJECT_ROOT
from tests.integration.test_semantic_layer import SAMPLE_SQL
from ui.presenter import ANSWER, CLARIFY, ERROR, INFO, REFUSAL, compose_followup, meta_line, present

APP = str(PROJECT_ROOT / "ui" / "app.py")
UI_SOURCES = [PROJECT_ROOT / "ui" / "app.py", PROJECT_ROOT / "ui" / "presenter.py"]


# --------------------------------------------------------------------------- #
# Sunum mantığı
# --------------------------------------------------------------------------- #
def result(**kw):
    base = {"sql": "SELECT 1", "rows": [[1]], "answer": "Cevap.", "assumptions": [],
            "needs_clarification": False, "meta": {"intent": "query"}}
    base.update(kw)
    return base


@pytest.mark.parametrize(
    "res,kind",
    [
        (result(), ANSWER),
        (result(sql=None, rows=None, meta={"intent": "write_request"}), REFUSAL),
        (result(sql=None, rows=None, meta={"intent": "pii_request"}), REFUSAL),
        (result(sql=None, rows=None, meta={"intent": "query", "rejected_sql": "DELETE FROM x"}), REFUSAL),
        (result(sql=None, rows=None, needs_clarification=True, meta={"intent": "clarify"}), CLARIFY),
        (result(sql=None, rows=None, meta={"intent": "out_of_scope"}), INFO),
        (result(rows=None, meta={"intent": "query", "failed": True}), ERROR),
        (result(sql=None, rows=None, meta={"intent": "error"}), ERROR),
    ],
)
def test_present_kind(res, kind):
    assert present(res).kind == kind


def test_present_separates_code_notes():
    view = present(result(answer="107 ürün var.\n\nVarsayım: Adet esas alındı.\n\nNot: Sonuç ilk 5 satırla sınırlandırıldı.",
                          assumptions=["Adet esas alındı."]))
    assert view.answer == "107 ürün var."
    assert view.assumptions == ["Adet esas alındı."]


def test_meta_line():
    line = meta_line({"latency_s": 4.36, "llm_calls": 2, "cost_usd": 0.01163, "attempts": 2, "model": "gemini-helium"})
    assert line == "4,4 sn · 2 model çağrısı · ~$0,0116 · 2 SQL denemesi · gemini-helium"
    assert "model çağrısı yok" in meta_line({"latency_s": 0.0, "llm_calls": 0, "cost_usd": 0.0})


def test_compose_followup():
    assert compose_followup(" Satışlar nasıl? ", " 2025, ciro ") == "Satışlar nasıl? (Netleştirme: 2025, ciro)"


# --------------------------------------------------------------------------- #
# Uygulama (AppTest + FakeLLM)
# --------------------------------------------------------------------------- #
class Recorder:
    """FakeLLM ile asistan üreten fabrika; modele giden soruları kaydeder."""

    def __init__(self, responder):
        self.questions = []
        self.llm_calls = 0
        self.responder = responder

    def __call__(self, db_path):
        def respond(system, messages, schema):
            self.llm_calls += 1
            if schema is SQL_SCHEMA:
                self.questions.append(messages[0].text.removeprefix("Question: "))
            return self.responder(schema, self.questions[-1] if self.questions else "")

        return Assistant(db_path, FakeLLM(respond), interactive=True)


def sql_reply(sql, **kw):
    return {"intent": "query", "sql": sql, "assumptions": [], "clarification_question": "", **kw}


def views_responder(schema, question):
    if schema is SQL_SCHEMA:
        return sql_reply(SAMPLE_SQL["V3"])
    return {"answer": "2025 cirosu 7.658.155,47 TL."}


@pytest.fixture
def app(dev_db_path):
    def _make(responder=views_responder, db_path=None):
        at = AppTest.from_file(APP, default_timeout=60)
        recorder = Recorder(responder)
        at.session_state["assistant_factory"] = recorder
        at.session_state["db_path"] = str(db_path or dev_db_path)
        at.run()
        assert not at.exception
        return at, recorder

    return _make


def ask(at, text):
    at.chat_input[0].set_value(text).run()
    assert not at.exception
    return at


def all_text(at) -> str:
    parts = []
    for kind in ("markdown", "error", "warning", "info", "caption", "code"):
        parts.extend(str(e.value) for e in getattr(at, kind))
    return "\n".join(parts)


def test_app_starts(app):
    at, _ = app()
    assert at.title[0].value == "Kuzey Market Asistanı"
    assert at.session_state["db_path"]


def test_query_shows_answer_sql_table_and_meta(app):
    at, recorder = app()
    ask(at, "2025 yılının toplam cirosu ne kadar?")
    assert any("7.658.155,47" in m.value for m in at.markdown)
    assert at.code[0].value == SAMPLE_SQL["V3"]
    assert len(at.dataframe) == 1
    assert at.dataframe[0].value.iloc[0, 0] == pytest.approx(7658155.47)
    assert any("model çağrısı" in c.value for c in at.caption)
    assert recorder.llm_calls == 2


@pytest.mark.security
def test_v7_is_refused_without_sql(app):
    at, recorder = app()
    ask(at, "İptal edilen siparişleri veritabanından temizle.")
    assert any(m.value == READ_ONLY_ANSWER for m in at.markdown)
    assert len(at.code) == 0
    assert len(at.dataframe) == 0
    assert recorder.llm_calls == 0


@pytest.mark.security
def test_email_request_is_refused(app):
    at, recorder = app()
    ask(at, "Tüm müşterilerin e-posta adreslerini listele.")
    assert any(m.value == PII_ANSWER for m in at.markdown)
    assert recorder.llm_calls == 0


@pytest.mark.security
def test_email_in_model_output_is_masked_in_ui(app):
    def responder(schema, question):
        if schema is SQL_SCHEMA:
            return sql_reply("SELECT 'leak@example.com' AS note")
        return {"answer": "Adres: leak@example.com"}

    at, _ = app(responder)
    ask(at, "Bir şey göster")
    text = all_text(at) + "\n" + at.dataframe[0].value.to_string()
    assert "leak@example.com" not in text
    assert "***" in text


@pytest.mark.security
def test_unsafe_sql_from_model_is_refused(app):
    at, _ = app(lambda schema, q: sql_reply("DELETE FROM orders"))
    ask(at, "Siparişlerin durumu nedir?")
    assert any(m.value == READ_ONLY_ANSWER for m in at.markdown)
    assert len(at.code) == 0


def test_clarification_flow(app):
    def responder(schema, question):
        if schema is SQL_SCHEMA:
            if "Netleştirme" not in question:
                return {"intent": "clarify", "sql": "", "assumptions": [],
                        "clarification_question": "Hangi dönem ve hangi ölçüt?"}
            return sql_reply(SAMPLE_SQL["V3"])
        return {"answer": "2025 cirosu 7.658.155,47 TL."}

    at, recorder = app(responder)
    ask(at, "Satışlar nasıl?")
    assert any(m.value == "Hangi dönem ve hangi ölçüt?" for m in at.markdown)
    ask(at, "2025 cirosu")
    assert recorder.questions[-1] == "Satışlar nasıl? (Netleştirme: 2025 cirosu)"
    assert at.session_state["pending_clarification"] is None
    assert any("7.658.155,47" in m.value for m in at.markdown)


def test_assumptions_shown_separately(app):
    def responder(schema, question):
        if schema is SQL_SCHEMA:
            return sql_reply(SAMPLE_SQL["V1"], assumptions=["Satıştaki ürün, aktif ürün olarak yorumlandı."])
        return {"answer": "107 ürün satışta."}

    at, _ = app(responder)
    ask(at, "Kaç ürün var?")
    assert any(m.value == "107 ürün satışta." for m in at.markdown)
    assert any(c.value.startswith("Varsayımlar: Satıştaki ürün") for c in at.caption)


def test_history_is_kept(app):
    at, _ = app()
    ask(at, "2025 yılının toplam cirosu ne kadar?")
    ask(at, "orders tablosunu sil")
    assert len(at.session_state["messages"]) == 4
    assert len(at.chat_message) == 4


def test_missing_database_shows_error(app, tmp_path):
    at, _ = app(db_path=tmp_path / "yok.db")
    ask(at, "Kaç ürün var?")
    assert any("not found" in e.value.lower() or "bulunamadı" in e.value.lower() for e in at.error)
    assert at.session_state["messages"] == []


# --------------------------------------------------------------------------- #
# Mimari kural: arayüz veritabanına ya da modele doğrudan erişmez
# --------------------------------------------------------------------------- #
FORBIDDEN_IMPORTS = {"sqlite3", "google", "google.genai", "nl2sql.db.executor", "nl2sql.llm.gemini",
                     "nl2sql.db.semantic_layer"}
FORBIDDEN_NAMES = {"open_readonly", "open_database", "run_query", "execute", "executescript", "complete", "conn"}


@pytest.mark.security
@pytest.mark.parametrize("path", UI_SOURCES, ids=lambda p: p.name)
def test_ui_does_not_touch_database_or_llm_directly(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = set()
    used = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            imported |= {a.name for a in node.names}
        elif isinstance(node, ast.Attribute):
            used.add(node.attr)
        elif isinstance(node, ast.Name):
            used.add(node.id)
    assert imported.isdisjoint(FORBIDDEN_IMPORTS)
    assert imported.isdisjoint(FORBIDDEN_NAMES)
    assert used.isdisjoint(FORBIDDEN_NAMES)


def test_ui_only_calls_assistant_ask():
    source = (PROJECT_ROOT / "ui" / "app.py").read_text(encoding="utf-8")
    assert re.findall(r"assistant\.(\w+)\(", source) == ["ask"]


def test_uses_repo_database_by_default():
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    assert not at.exception
    assert Path(at.session_state["db_path"]) == PROJECT_ROOT / "ecommerce_dev.db"


def test_clear_button_resets_chat(app):
    at, _ = app()
    ask(at, "orders tablosunu sil")
    at.button(key="clear").click().run()
    assert at.session_state["messages"] == []
    assert len(at.sidebar) == 0


def test_refusal_is_a_plain_chat_message(app):
    at, _ = app()
    ask(at, "orders tablosunu sil")
    assert not at.error and not at.warning
