"""Komut satırı arayüzü.

    python ask.py --db ecommerce.db --question "2025 yılının cirosu ne kadar?"
    python ask.py --db ecommerce.db --batch questions.json --out results.json

Tek soruda sonuç JSON olarak stdout'a yazılır (--out verilirse dosyaya da).
Çıktıda yalnızca id, question, sql, rows ve answer bulunur; --details varsayımları,
netleştirme bayrağını ve gecikme / maliyet / token bilgisini (meta) de ekler.
Batch girdisi `[{"id": ..., "question": ...}, ...]` listesidir; id yoksa sıra
numarasından üretilir. Bir sorudaki hata diğerlerini etkilemez; o soru hata
mesajıyla yazılır. Çıktı dosyası sonunda tek seferde yazılır.

Çıkış kodları: 0 başarı, 2 kullanım / ayar / girdi hatası (dosya yazılmaz).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Callable

from nl2sql.assistant import Assistant
from nl2sql.config import ConfigError, Settings
from nl2sql.db.connection import DatabaseOpenError
from nl2sql.env import load_dotenv
from nl2sql.llm.base import LLMClient, LLMConfigError

EXIT_OK = 0
EXIT_USAGE = 2

OUTPUT_FIELDS = ("id", "question", "sql", "rows", "answer")

INTERNAL_ERROR_ANSWER = "Bu soru işlenirken beklenmeyen bir hata oluştu."

LLMFactory = Callable[[Settings], LLMClient]


class InputError(Exception):
    """Invalid command line input (batch file, paths)."""


def default_llm_factory(settings: Settings) -> LLMClient:
    from nl2sql.llm.gemini import GeminiClient

    return GeminiClient(
        settings.model, temperature=settings.temperature, thinking_level=settings.thinking_level
    )


def load_batch(path: str | Path) -> list[dict]:
    path = Path(path)
    if not path.is_file():
        raise InputError(f"Batch file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError as e:
        raise InputError(f"Batch file is not UTF-8 text: {path}") from e
    except json.JSONDecodeError as e:
        raise InputError(f"Batch file is not valid JSON ({e.msg}, line {e.lineno}): {path}") from e
    if not isinstance(data, list):
        raise InputError("Batch file must contain a JSON list of questions")

    items = []
    for n, entry in enumerate(data, 1):
        if not isinstance(entry, dict):
            entry = {"question": None}
        item_id = entry.get("id")
        item_id = str(item_id) if item_id not in (None, "") else f"q{n}"
        items.append({"id": item_id, "question": entry.get("question")})
    return items


def _error_record(item_id: str, question, message: str) -> dict:
    return {
        "id": item_id,
        "question": question,
        "sql": None,
        "rows": None,
        "answer": INTERNAL_ERROR_ANSWER,
        "assumptions": [],
        "needs_clarification": False,
        "meta": {"error": message},
    }


def answer_one(assistant: Assistant, item_id: str, question) -> dict:
    if not isinstance(question, str):
        return _error_record(item_id, question, "question must be a string")
    try:
        result = assistant.ask(question)
    except Exception as e:  # noqa: BLE001 - tek bir soru tüm batch'i durdurmamalı
        return _error_record(item_id, question, f"{type(e).__name__}: {e}")
    return {"id": item_id, **result}


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ask.py",
        description="Answer Turkish business questions over a SQLite database (read-only).",
    )
    p.add_argument("--db", required=True, help="Path to the SQLite database")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--question", help="A single question")
    mode.add_argument("--batch", help="JSON file with a list of {id, question}")
    p.add_argument("--out", help="Output JSON file (required with --batch)")
    p.add_argument("--model", help="Override the language model name")
    p.add_argument("--details", action="store_true",
                   help="Also output assumptions, clarification flag and meta (latency, cost, tokens)")
    p.add_argument("--verbose", "-v", action="store_true", help="Print progress to stderr")
    return p


def _log(enabled: bool, message: str) -> None:
    if enabled:
        print(message, file=sys.stderr, flush=True)


def main(argv: list[str] | None = None, llm_factory: LLMFactory | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.batch and not args.out:
        parser.error("--out is required with --batch")
    if args.batch and args.out and Path(args.out).resolve() == Path(args.batch).resolve():
        parser.error("--out must differ from --batch")

    load_dotenv()
    try:
        settings = Settings.from_env()
        if args.model:
            settings = replace(settings, model=args.model)
        items = load_batch(args.batch) if args.batch else [{"id": "q1", "question": args.question}]
        llm = (llm_factory or default_llm_factory)(settings)
        assistant = Assistant(args.db, llm, settings, interactive=False)
    except (ConfigError, InputError, LLMConfigError, DatabaseOpenError) as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_USAGE

    results = []
    with assistant:
        for n, item in enumerate(items, 1):
            start = time.perf_counter()
            record = answer_one(assistant, item["id"], item["question"])
            results.append(record)
            error = record["meta"].get("error")
            if error:
                print(f"error in {item['id']}: {error}", file=sys.stderr, flush=True)
            status = "error" if error else "ok"
            _log(args.verbose, f"[{n}/{len(items)}] {item['id']} {status} {time.perf_counter() - start:.1f}s")

    if not args.details:
        results = [{k: r.get(k) for k in OUTPUT_FIELDS} for r in results]

    if args.batch:
        write_json(Path(args.out), results)
        _log(args.verbose, f"wrote {len(results)} results to {args.out}")
    else:
        if args.out:
            write_json(Path(args.out), results[0])
        print(json.dumps(results[0], ensure_ascii=False, indent=2, default=str))
    return EXIT_OK
