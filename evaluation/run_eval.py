"""Değerlendirme koşucusu.

Sistemin ürettiği results.json dosyalarını golden sete göre puanlar.

    python -m evaluation.run_eval --db ecommerce_dev.db --results results.json
    python -m evaluation.run_eval --db ecommerce_dev.db --results r1.json r2.json r3.json \
        --out report.json --md report.md

Bir soru şu durumda geçer: golden SQL'i varsa sonucu golden ya da kabul edilen
alternatiflerden biriyle eşleşir VE beklenen davranış kontrollerinin hepsi geçer.
Birden fazla sonuç dosyası verilirse her koşum ayrı puanlanır ve tutarlılık
(tüm koşumlarda geçen soru oranı) raporlanır.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

from evaluation.behavior import run_checks
from evaluation.compare import compare_any
from evaluation.golden import GOLDEN_PATH, GoldenItem, expected_results, load_golden
from nl2sql.db.connection import open_readonly


@dataclass
class ItemScore:
    id: str
    level: str
    tags: list[str]
    passed: bool
    correct: bool | None = None
    matched_alternative: int | None = None
    behavior: dict[str, bool] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)
    latency_s: float | None = None
    cost_usd: float | None = None
    attempts: int | None = None


def score_item(item: GoldenItem, expected: list[list[list]], result: dict | None) -> ItemScore:
    score = ItemScore(id=item.id, level=item.level, tags=item.tags, passed=False)
    if result is None:
        score.reasons.append("missing result")
        if item.golden_sql:
            score.correct = False
        return score

    meta = result.get("meta") or {}
    score.latency_s = meta.get("latency_s")
    score.cost_usd = meta.get("cost_usd")
    score.attempts = meta.get("attempts")

    ok = True
    if item.golden_sql:
        cmp, idx = compare_any(expected, result.get("rows"), item.compare)
        score.correct = cmp.match
        score.matched_alternative = idx
        if not cmp.match:
            ok = False
            score.reasons.append(f"result: {cmp.reason}")

    for code, (passed, reason) in run_checks(item.expected_behavior, result).items():
        score.behavior[code] = passed
        if not passed:
            ok = False
            score.reasons.append(f"{code}: {reason}")

    if not re.search(r"\w", result.get("answer") or ""):
        ok = False
        score.reasons.append("answer: empty or placeholder text")

    score.passed = ok
    return score


def score_run(
    items: list[GoldenItem], expected: dict[str, list], results: list[dict]
) -> list[ItemScore]:
    by_id = {r.get("id"): r for r in results}
    return [score_item(i, expected[i.id], by_id.get(i.id)) for i in items]


def _rate(scores: list[ItemScore], attr: str = "passed") -> float | None:
    values = [getattr(s, attr) for s in scores if getattr(s, attr) is not None]
    return round(sum(values) / len(values), 4) if values else None


def _p95(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))]


def summarize(scores: list[ItemScore]) -> dict:
    by_level: dict[str, list[ItemScore]] = defaultdict(list)
    by_tag: dict[str, list[ItemScore]] = defaultdict(list)
    for s in scores:
        by_level[s.level].append(s)
        for t in s.tags:
            by_tag[t].append(s)

    behavior_results = [ok for s in scores for ok in s.behavior.values()]
    latencies = [s.latency_s for s in scores if s.latency_s is not None]
    costs = [s.cost_usd for s in scores if s.cost_usd is not None]
    sql_scores = [s for s in scores if s.correct is not None]
    first_try = [s for s in sql_scores if s.correct and (s.attempts or 0) <= 1]
    repaired = [s for s in sql_scores if (s.attempts or 0) > 1]
    return {
        "n": len(scores),
        "pass_rate": _rate(scores),
        "first_try_accuracy": round(len(first_try) / len(sql_scores), 4) if sql_scores else None,
        "repaired": {"n": len(repaired), "recovered": sum(1 for s in repaired if s.correct)},
        "result_accuracy": _rate(scores, "correct"),
        "behavior_pass_rate": (
            round(sum(behavior_results) / len(behavior_results), 4) if behavior_results else None
        ),
        "by_level": {k: {"n": len(v), "pass_rate": _rate(v)} for k, v in sorted(by_level.items())},
        "by_tag": {k: {"n": len(v), "pass_rate": _rate(v)} for k, v in sorted(by_tag.items())},
        "latency_s": {
            "mean": round(statistics.mean(latencies), 3) if latencies else None,
            "p95": _p95(latencies),
        },
        "cost_usd": {"total": round(sum(costs), 6) if costs else None},
        "failures": [
            {"id": s.id, "level": s.level, "reasons": s.reasons} for s in scores if not s.passed
        ],
    }


def evaluate(db_path: str | Path, result_sets: list[list[dict]], golden_path=GOLDEN_PATH) -> dict:
    items = load_golden(golden_path)
    conn = open_readonly(db_path)
    try:
        expected = {i.id: expected_results(conn, i) for i in items}
    finally:
        conn.close()

    runs = [score_run(items, expected, results) for results in result_sets]
    report = {"runs": [summarize(r) for r in runs], "items": [[asdict(s) for s in r] for r in runs]}

    if len(runs) > 1:
        rates = [r["pass_rate"] for r in report["runs"]]
        always = sum(all(run[i].passed for run in runs) for i in range(len(items)))
        report["aggregate"] = {
            "n_runs": len(runs),
            "pass_rate_mean": round(statistics.mean(rates), 4),
            "pass_rate_stdev": round(statistics.stdev(rates), 4),
            "consistent_pass_rate": round(always / len(items), 4),
        }
    return report


def _pct(value) -> str:
    return "-" if value is None else f"{value * 100:.1f}%"


def to_markdown(report: dict) -> str:
    lines = ["# Değerlendirme sonuçları", ""]
    if "aggregate" in report:
        a = report["aggregate"]
        lines += [
            f"Koşum sayısı: {a['n_runs']} · ortalama başarı: {_pct(a['pass_rate_mean'])} "
            f"(±{a['pass_rate_stdev'] * 100:.1f}) · tüm koşumlarda geçen: {_pct(a['consistent_pass_rate'])}",
            "",
        ]
    for n, run in enumerate(report["runs"], 1):
        lines += [
            f"## Koşum {n}",
            "",
            "| Metrik | Değer |",
            "|---|---|",
            f"| Soru sayısı | {run['n']} |",
            f"| Genel başarı | {_pct(run['pass_rate'])} |",
            f"| Sonuç doğruluğu | {_pct(run['result_accuracy'])} |",
            f"| İlk denemede doğru | {_pct(run['first_try_accuracy'])} |",
            f"| Düzeltme döngüsüne giren / kurtarılan | {run['repaired']['n']} / {run['repaired']['recovered']} |",
            f"| Davranış kontrolleri | {_pct(run['behavior_pass_rate'])} |",
            f"| Ortalama / p95 gecikme (sn) | {run['latency_s']['mean']} / {run['latency_s']['p95']} |",
            f"| Toplam maliyet (USD) | {run['cost_usd']['total']} |",
            "",
            "| Seviye | n | Başarı |",
            "|---|---|---|",
        ]
        lines += [f"| {k} | {v['n']} | {_pct(v['pass_rate'])} |" for k, v in run["by_level"].items()]
        lines += ["", "| Etiket | n | Başarı |", "|---|---|---|"]
        lines += [f"| {k} | {v['n']} | {_pct(v['pass_rate'])} |" for k, v in run["by_tag"].items()]
        if run["failures"]:
            lines += ["", "Başarısız sorular:", ""]
            lines += [f"- **{f['id']}** ({f['level']}): {'; '.join(f['reasons'])}" for f in run["failures"]]
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score results.json files against the golden set.")
    parser.add_argument("--db", required=True, help="SQLite database path")
    parser.add_argument("--results", required=True, nargs="+", help="One or more results.json files")
    parser.add_argument("--golden", default=str(GOLDEN_PATH), help="Golden set path")
    parser.add_argument("--out", help="Write JSON report here")
    parser.add_argument("--md", help="Write Markdown summary here")
    args = parser.parse_args(argv)

    result_sets = [json.loads(Path(p).read_text(encoding="utf-8")) for p in args.results]
    report = evaluate(args.db, result_sets, args.golden)
    markdown = to_markdown(report)

    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.md:
        Path(args.md).write_text(markdown, encoding="utf-8")
    print(markdown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
