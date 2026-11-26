"""Метрики качества и скорости поиска по размеченному эталону (глава 3).

    python -X utf8 tools/run_eval.py                    # все системы
    python -X utf8 tools/run_eval.py --no-rerank        # без медленного cross-encoder
    python -X utf8 tools/run_eval.py --out data/eval/results.json

Оцениваются только запросы, у которых размечен весь пул. Неразмеченные товары
в выдаче (если система изменилась после сбора пула) считаются нерелевантными
и подсчитываются отдельно — их доля показывает, не пора ли доразметить пул.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from searchfast.db import connect  # noqa: E402
from searchfast.evaluation import (EVAL_DIR, QUERY_TYPES, bootstrap_ci, load_qrels, load_queries,  # noqa: E402
                                   paired_bootstrap_p, score_run)
from searchfast.systems import Runner  # noqa: E402

MAIN = ("ndcg@10", "mrr@10", "precision@5", "recall@20")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-rerank", action="store_true")
    ap.add_argument("--baseline", default="legacy_rules")
    ap.add_argument("--out", type=Path, default=EVAL_DIR / "results.json")
    args = ap.parse_args()

    queries = load_queries()
    qrels = load_qrels()
    pool = json.loads((EVAL_DIR / "pool.json").read_text(encoding="utf-8"))["pool"]
    complete = [q for q in queries if pool.get(q["id"]) and all(k in qrels.get(q["id"], {}) for k in pool[q["id"]])]
    if not complete:
        print("Нет полностью размеченных запросов — сначала разметка (http://127.0.0.1:8770/label).")
        return 1
    print(f"Полностью размечено запросов: {len(complete)} из {len(queries)}")

    with connect() as conn:
        runner = Runner(conn, rerank=not args.no_rerank)
        systems = runner.available()
        runs: dict[str, dict[str, list[str]]] = {s: {} for s in systems}
        lat: dict[str, list[float]] = {s: [] for s in systems}
        for s in systems:                                   # прогрев: загрузка моделей не в счёт
            runner.run(s, "прогрев", 10)
        for q in complete:
            for s in systems:
                runner.engine._qcache.clear()       # честный замер: вектор запроса не берётся из кэша
                ranked, ms = runner.run(s, q["text"], 20)
                runs[s][q["id"]] = ranked
                lat[s].append(ms)

    scores = {s: score_run(s, runs[s], qrels) for s in systems}
    empty = {s: sum(1 for q in complete if not runs[s][q["id"]]) for s in systems}
    unjudged = {s: sum(1 for q in complete for k in runs[s][q["id"]][:10] if k not in qrels[q["id"]])
                for s in systems}

    def fmt_row(name, vals):
        return f"{name:15}" + "".join(f"{v:>13}" for v in vals)

    print("\nКачество (все запросы), [95% ДИ]")
    print(fmt_row("система", MAIN))
    report: dict = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "queries": len(complete), "systems": {}}
    for s in systems:
        cells, entry = [], {}
        for m in MAIN:
            vals = [scores[s].per_query[q][m] for q in scores[s].per_query]
            mean = sum(vals) / len(vals)
            lo, hi = bootstrap_ci(vals)
            cells.append(f"{mean:.3f}")
            entry[m] = {"mean": mean, "ci95": [lo, hi]}
        report["systems"][s] = {"all": entry}
        print(fmt_row(s, cells) + f"   [{entry['ndcg@10']['ci95'][0]:.3f}–{entry['ndcg@10']['ci95'][1]:.3f}]")

    print("\nNDCG@10 по типам запросов")
    types = [t for t in QUERY_TYPES if any(q["type"] == t for q in complete)]
    print(fmt_row("система", [f"{t}" for t in types]))
    for s in systems:
        cells = []
        for t in types:
            ids = [q["id"] for q in complete if q["type"] == t]
            v = scores[s].mean("ndcg@10", ids)
            report["systems"][s].setdefault("by_type", {})[t] = v
            cells.append(f"{v:.3f}")
        print(fmt_row(s, cells))

    if args.baseline in systems:
        print(f"\nЗначимость улучшения NDCG@10 относительно {args.baseline} (парный bootstrap, p < 0.05 — значимо)")
        ids = list(scores[args.baseline].per_query)
        base = [scores[args.baseline].per_query[q]["ndcg@10"] for q in ids]
        for s in systems:
            if s == args.baseline:
                continue
            other = [scores[s].per_query[q]["ndcg@10"] for q in ids]
            p = paired_bootstrap_p(base, other)
            diff = sum(other) / len(other) - sum(base) / len(base)
            report["systems"][s]["vs_baseline"] = {"diff": diff, "p": p}
            print(f"  {s:15} Δ = {diff:+.3f}   p = {p:.4f}{'  ✓' if p < 0.05 else ''}")

    pairs = [("bm25", "bm25_plain", "словарь понятий"), ("dense", "bm25", "нейросеть против BM25"),
             ("hybrid_text", "dense", "гибрид против одной нейросети"), ("hybrid", "hybrid_text", "канал ТТХ"),
             ("hybrid_rerank", "hybrid", "переранжирование")]
    print("\nПопарные сравнения NDCG@10 (парный bootstrap)")
    report["pairs"] = {}
    for b_sys, a_sys, label in pairs:
        if a_sys in systems and b_sys in systems:
            ids = list(scores[a_sys].per_query)
            a = [scores[a_sys].per_query[q]["ndcg@10"] for q in ids]
            b = [scores[b_sys].per_query[q]["ndcg@10"] for q in ids]
            p = paired_bootstrap_p(a, b)
            diff = sum(b) / len(b) - sum(a) / len(a)
            report["pairs"][f"{b_sys}_vs_{a_sys}"] = {"diff": diff, "p": p}
            print(f"  {label:32} {b_sys} vs {a_sys}: Δ = {diff:+.3f}  p = {p:.4f}{'  ✓' if p < 0.05 else ''}")

    print("\nСкорость, мс на запрос (после прогрева, без кэша векторов запросов)")
    print(fmt_row("система", ["p50", "p95", "среднее"]))
    for s in systems:
        v = sorted(lat[s])
        p50, p95 = v[len(v) // 2], v[min(len(v) - 1, int(0.95 * len(v)))]
        report["systems"][s]["latency_ms"] = {"p50": p50, "p95": p95, "mean": statistics.mean(v)}
        print(fmt_row(s, [f"{p50:.1f}", f"{p95:.1f}", f"{statistics.mean(v):.1f}"]))

    print("\nЗапросов с пустой выдачей: " + ", ".join(f"{s}: {n}" for s, n in empty.items()))
    report["empty_results"] = empty
    print("\nНеразмеченных товаров в top-10 (если много — пул устарел, доразметьте):")
    print("  " + ", ".join(f"{s}: {n}" for s, n in unjudged.items()))
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nСохранено: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
