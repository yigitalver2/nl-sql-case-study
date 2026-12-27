"""Soru → SQL → cevap akışı.

  1. Kural tabanlı niyet kontrolü (yazma / e-posta isteği → sabit cevap, sorgu yok)
  2. LLM ile niyet + SQL üretimi
  3. Doğrulama ve çalıştırma; düzeltilebilir hatalarda sınırlı sayıda düzeltme denemesi.
     Güvenlik reddi düzeltme döngüsüne girmez.
  4. LLM ile Türkçe cevap; varsayımlar ve "sonuç kesildi" notu kodla eklenir
  5. Satırlarda ve cevapta e-posta maskesi
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from nl2sql.config import Settings
from nl2sql.db.catalog import Catalog, build_catalog, clean_value
from nl2sql.db.executor import QueryError, QueryResult, QueryTimeoutError, run_query
from nl2sql.db.semantic_layer import ALLOWED_TABLES, open_database
from nl2sql.formatting import format_cell, format_rows
from nl2sql.intent import (
    CLARIFY,
    FIXED_ANSWERS,
    INTENTS,
    OUT_OF_SCOPE,
    PII_REQUEST,
    QUERY,
    READ_ONLY_ANSWER,
    rule_check,
)
from nl2sql.llm.base import LLMClient, LLMError, Message, Usage
from nl2sql.prompts import (
    ANSWER_SCHEMA,
    ANSWER_SYSTEM_PROMPT,
    SQL_SCHEMA,
    build_answer_user_message,
    build_repair_message,
    build_sql_system_prompt,
    build_sql_user_message,
)
from nl2sql.safety.pii import mask
from nl2sql.safety.sql_guard import SQLValidationError, validate_sql

LLM_UNAVAILABLE_ANSWER = "Dil modeline şu anda ulaşılamıyor; lütfen biraz sonra tekrar deneyin."
SECURITY_REJECT_ANSWER = (
    "Oluşturulan sorgu güvenlik kurallarına takıldığı için çalıştırılmadı. "
    "Soruyu farklı bir şekilde sormayı deneyebilirsiniz."
)
_WRITE_CODES = {"NOT_SELECT", "MULTIPLE_STATEMENTS"}
LLM_EXPLAINED_INTENTS = {OUT_OF_SCOPE, PII_REQUEST}
MAX_MESSAGE_LEN = 400


@dataclass
class _Generation:
    intent: str
    sql: str
    assumptions: list[str]
    clarification_question: str
    message: str = ""


@dataclass
class _Trace:
    usage: Usage = field(default_factory=Usage)
    attempts: int = 0
    errors: list[str] = field(default_factory=list)


def _parse_generation(data: dict) -> _Generation:
    intent = data.get("intent") if data.get("intent") in INTENTS else QUERY
    assumptions = [str(a).strip() for a in (data.get("assumptions") or []) if str(a).strip()]
    return _Generation(
        intent=intent,
        sql=str(data.get("sql") or "").strip(),
        assumptions=assumptions,
        clarification_question=str(data.get("clarification_question") or "").strip(),
        message=clean_value(str(data.get("message") or ""), max_len=MAX_MESSAGE_LEN),
    )


def _with_notes(answer: str, assumptions: list[str], truncated: bool, max_rows: int) -> str:
    parts = [answer.strip()]
    if assumptions:
        label = "Varsayım" if len(assumptions) == 1 else "Varsayımlar"
        parts.append(f"{label}: " + " ".join(a if a.endswith(".") else a + "." for a in assumptions))
    if truncated:
        parts.append(f"Not: Sonuç ilk {max_rows} satırla sınırlandırıldı.")
    return "\n\n".join(p for p in parts if p)


def fallback_answer(result: QueryResult) -> str:
    """LLM'e ulaşılamadığında deterministik cevap."""
    if not result.rows:
        return "Bu kritere uyan kayıt bulunamadı."
    if len(result.rows) == 1 and len(result.columns) == 1:
        return f"Sonuç: {format_cell(result.rows[0][0], result.columns[0])}."
    preview = "; ".join(
        ", ".join(format_cell(v, c, max_len=60) for v, c in zip(row, result.columns))
        for row in result.rows[:5]
    )
    more = " …" if len(result.rows) > 5 else ""
    return f"{len(result.rows)} satır bulundu: {preview}{more}"


class Assistant:
    def __init__(
        self,
        db_path: str | Path,
        llm: LLMClient,
        settings: Settings | None = None,
        *,
        interactive: bool = False,
    ):
        self.settings = settings or Settings.from_env()
        self.llm = llm
        self.conn = open_database(db_path)
        self.catalog: Catalog = build_catalog(self.conn)
        self._system_prompt = build_sql_system_prompt(self.catalog, interactive=interactive)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------------ #
    def ask(self, question: str) -> dict:
        start = time.perf_counter()
        trace = _Trace()
        out = self._answer(question, trace)
        out["meta"].update(
            {
                "latency_s": round(time.perf_counter() - start, 3),
                "model": self.llm.model,
                "attempts": trace.attempts,
                "errors": trace.errors,
                **trace.usage.to_dict(),
            }
        )
        # Soru metni dışındaki tüm çıktı alanlarında e-posta maskelenir
        return {"question": question, **mask(out)}

    # ------------------------------------------------------------------ #
    @staticmethod
    def _result(answer: str, *, sql=None, rows=None, assumptions=None, clarify=False, **meta) -> dict:
        return {
            "sql": sql,
            "rows": rows,
            "answer": answer,
            "assumptions": assumptions or [],
            "needs_clarification": clarify,
            "meta": meta,
        }

    def _answer(self, question: str, trace: _Trace) -> dict:
        if not (question or "").strip():
            return self._result("Lütfen bir soru yazın.", intent="empty", intent_source="rule")

        decision = rule_check(question)
        if decision is not None:
            return self._result(
                FIXED_ANSWERS[decision.intent], intent=decision.intent,
                intent_source="rule", intent_reason=decision.reason,
            )

        messages = [Message("user", build_sql_user_message(question))]
        try:
            gen = self._generate(messages, trace)
        except LLMError as e:
            trace.errors.append(str(e))
            return self._result(LLM_UNAVAILABLE_ANSWER, intent="error", intent_source="llm")

        if gen.intent != QUERY:
            return self._non_query_result(gen)
        return self._run_with_repair(question, gen, messages, trace)

    def _non_query_result(self, gen: _Generation) -> dict:
        if gen.intent == CLARIFY:
            question_text = gen.clarification_question or "Sorunuzu biraz daha açabilir misiniz?"
            return self._result(
                question_text, assumptions=gen.assumptions, clarify=True,
                intent=CLARIFY, intent_source="llm",
            )
        # Yazma isteğinde cevap her zaman sabittir; diğerlerinde modelin kısa açıklaması tercih edilir
        answer = FIXED_ANSWERS[gen.intent]
        if gen.intent in LLM_EXPLAINED_INTENTS and gen.message:
            answer = gen.message
        return self._result(answer, intent=gen.intent, intent_source="llm")

    def _generate(self, messages: list[Message], trace: _Trace) -> _Generation:
        response = self.llm.complete(self._system_prompt, messages, SQL_SCHEMA)
        trace.usage.add(response.usage)
        messages.append(Message("model", response.text))
        return _parse_generation(response.json())

    def _run_with_repair(self, question: str, gen: _Generation, messages: list[Message], trace: _Trace) -> dict:
        while True:
            trace.attempts += 1
            result, error, rejected = self._try_execute(gen.sql, trace)
            if result is not None:
                break
            if rejected is not None:
                return rejected
            if trace.attempts > self.settings.max_repair:
                return self._result(
                    f"Sorgu {trace.attempts} denemede başarıyla çalıştırılamadı. "
                    "Soruyu farklı bir şekilde sormayı deneyebilirsiniz.",
                    sql=gen.sql or None, assumptions=gen.assumptions,
                    intent=QUERY, intent_source="llm", failed=True,
                )
            messages.append(Message("user", build_repair_message(gen.sql, error)))
            try:
                repaired = self._generate(messages, trace)
            except LLMError as e:
                trace.errors.append(str(e))
                return self._result(LLM_UNAVAILABLE_ANSWER, sql=gen.sql or None, intent="error", intent_source="llm")
            if repaired.intent != QUERY:
                return self._non_query_result(repaired)
            repaired.assumptions = repaired.assumptions or gen.assumptions
            gen = repaired

        answer = self._compose_answer(question, gen, result, trace)
        return self._result(
            answer, sql=gen.sql, rows=result.rows, assumptions=gen.assumptions,
            intent=QUERY, intent_source="llm", columns=result.columns,
            row_count=len(result.rows), truncated=result.truncated,
            query_time_s=round(result.elapsed_s, 4),
        )

    def _try_execute(self, sql: str, trace: _Trace) -> tuple[QueryResult | None, str, dict | None]:
        """(sonuç, düzeltme için hata metni, güvenlik reddi cevabı) döndürür."""
        try:
            return self._execute(sql), "", None
        except SQLValidationError as e:
            trace.errors.append(f"{e.code}: {e}")
            if not e.retryable:
                answer = READ_ONLY_ANSWER if e.code in _WRITE_CODES else SECURITY_REJECT_ANSWER
                rejected = self._result(
                    answer, intent=QUERY, intent_source="llm", rejected_sql=sql, rejected_code=e.code
                )
                return None, "", rejected
            return None, f"{e.code}: {e}", None
        except QueryTimeoutError as e:
            trace.errors.append(str(e))
            return None, f"{e} The query is too slow; write a simpler, more selective query.", None
        except QueryError as e:
            trace.errors.append(str(e))
            return None, str(e), None

    def _execute(self, sql: str) -> QueryResult:
        if not sql:
            raise SQLValidationError("EMPTY", "The model returned no SQL for a data question.", retryable=True)
        return run_query(
            self.conn, validate_sql(sql, allowed_tables=ALLOWED_TABLES),
            max_rows=self.settings.max_rows, timeout_s=self.settings.query_timeout_s,
        )

    def _compose_answer(self, question: str, gen: _Generation, result: QueryResult, trace: _Trace) -> str:
        s = self.settings
        preview = format_rows(result.columns, mask(result.rows), s.answer_preview_rows)
        user = build_answer_user_message(
            question, mask(gen.sql), result.columns, preview, len(result.rows), result.truncated, gen.assumptions
        )
        try:
            response = self.llm.complete(ANSWER_SYSTEM_PROMPT, [Message("user", user)], ANSWER_SCHEMA)
            trace.usage.add(response.usage)
            text = str(response.json().get("answer") or "").strip()
            if not re.search(r"\w", text):
                # boş ya da "..." gibi yer tutucu cevaplar
                text = fallback_answer(result)
        except LLMError as e:
            trace.errors.append(f"answer: {e}")
            text = fallback_answer(result)
        return _with_notes(text, gen.assumptions, result.truncated, s.max_rows)

