"""Asistan sonucunu arayüzde gösterilecek biçime çevirir.

Streamlit'ten bağımsızdır; arayüzün neyi nasıl göstereceği burada belirlenir:
cevap türü (cevap / red / netleştirme / bilgi / hata), cevap metni, ayrı
gösterilecek varsayımlar ve gecikme–maliyet satırı.
"""

from __future__ import annotations

from dataclasses import dataclass, field

ANSWER = "answer"
REFUSAL = "refusal"
CLARIFY = "clarify"
INFO = "info"
ERROR = "error"

_REFUSAL_INTENTS = {"write_request", "pii_request"}
# Cevap metnine kodla eklenen notlar; arayüzde ayrı gösterilir
_NOTE_PREFIXES = ("Varsayım:", "Varsayımlar:")
_TRUNCATION_PREFIX = "Not: Sonuç ilk"


@dataclass
class View:
    kind: str
    answer: str
    assumptions: list[str] = field(default_factory=list)
    sql: str | None = None
    columns: list[str] = field(default_factory=list)
    rows: list[list] | None = None
    truncated: bool = False
    meta_line: str = ""


def _kind(result: dict) -> str:
    meta = result.get("meta") or {}
    if meta.get("intent") in _REFUSAL_INTENTS or meta.get("rejected_sql"):
        return REFUSAL
    if result.get("needs_clarification"):
        return CLARIFY
    if meta.get("error") or meta.get("failed") or meta.get("intent") == "error":
        return ERROR
    if meta.get("intent") == "out_of_scope" or result.get("sql") is None:
        return INFO
    return ANSWER


def _strip_notes(answer: str) -> str:
    paragraphs = [p for p in answer.split("\n\n")]
    kept = [p for p in paragraphs if not p.startswith(_NOTE_PREFIXES) and not p.startswith(_TRUNCATION_PREFIX)]
    return "\n\n".join(kept).strip() or answer.strip()


def _tr_decimal(value: float, digits: int) -> str:
    return f"{value:.{digits}f}".replace(".", ",")


def meta_line(meta: dict) -> str:
    parts = []
    if meta.get("latency_s") is not None:
        parts.append(f"{_tr_decimal(meta['latency_s'], 1)} sn")
    calls = meta.get("llm_calls")
    if calls is not None:
        parts.append("model çağrısı yok" if calls == 0 else f"{calls} model çağrısı")
    if meta.get("cost_usd"):
        parts.append(f"~${_tr_decimal(meta['cost_usd'], 4)}")
    if (meta.get("attempts") or 0) > 1:
        parts.append(f"{meta['attempts']} SQL denemesi")
    if meta.get("model"):
        parts.append(meta["model"])
    return " · ".join(parts)


def present(result: dict) -> View:
    meta = result.get("meta") or {}
    return View(
        kind=_kind(result),
        answer=_strip_notes(result.get("answer") or ""),
        assumptions=list(result.get("assumptions") or []),
        sql=result.get("sql"),
        columns=list(meta.get("columns") or []),
        rows=result.get("rows"),
        truncated=bool(meta.get("truncated")),
        meta_line=meta_line(meta),
    )


def compose_followup(original_question: str, reply: str) -> str:
    """Netleştirme sorusuna verilen cevabı ilk soruyla birleştirir."""
    return f"{original_question.strip()} (Netleştirme: {reply.strip()})"
