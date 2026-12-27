"""Golden set sorularını sisteme sordurup results.json dosyaları üretir.

Çıktı biçimi `ask.py --batch --details` ile aynıdır. Sorular sırayla işlenir.

    python -m evaluation.collect --db ecommerce_dev.db --runs 3 --tag baseline
    python -m evaluation.collect --db variant.db --runs 1 --tag variant

Dosyalar evaluation/runs/<tag>_run<N>.json olarak yazılır.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from evaluation.golden import GOLDEN_PATH, load_golden
from nl2sql.assistant import Assistant
from nl2sql.cli import answer_one, default_llm_factory, write_json
from nl2sql.config import Settings
from nl2sql.env import load_dotenv

RUNS_DIR = Path(__file__).resolve().parent / "runs"


def collect(
    db_path: str | Path,
    items: list[tuple[str, str]],
    *,
    llm_factory,
    settings: Settings,
    progress=None,
) -> list[dict]:
    results = []
    with Assistant(db_path, llm_factory(settings), settings) as assistant:
        for item_id, question in items:
            record = answer_one(assistant, item_id, question)
            results.append(record)
            if progress:
                progress(record)
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the golden questions through the assistant.")
    parser.add_argument("--db", required=True)
    parser.add_argument("--golden", default=str(GOLDEN_PATH))
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--only", nargs="*", help="Only these question ids")
    parser.add_argument("--out-dir", default=str(RUNS_DIR))
    args = parser.parse_args(argv)

    load_dotenv(".env")
    settings = Settings.from_env()
    items = [(i.id, i.question) for i in load_golden(args.golden) if not args.only or i.id in args.only]
    out_dir = Path(args.out_dir)

    for run in range(1, args.runs + 1):
        start = time.perf_counter()
        done = [0]

        def progress(record, total=len(items)):
            done[0] += 1
            print(f"\r[{args.tag} run {run}] {done[0]}/{total}", end="", file=sys.stderr, flush=True)

        results = collect(
            args.db, items, llm_factory=default_llm_factory, settings=settings, progress=progress,
        )
        path = out_dir / f"{args.tag}_run{run}.json"
        write_json(path, results)
        cost = sum((r["meta"].get("cost_usd") or 0) for r in results)
        print(f"\n{path} ({time.perf_counter() - start:.0f}s, ~${cost:.3f})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
