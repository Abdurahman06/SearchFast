"""Пул кандидатов для разметки: объединение top-N всех систем по каждому запросу.

Порядок внутри пула перемешан (с фиксированным seed): разметчик не видит, какая
система нашла товар и на каком месте — оценки не смещены в пользу системы.

    python -X utf8 tools/eval_pool.py            # data/eval/pool.json + products.json
    python -X utf8 tools/eval_pool.py --depth 10 --no-rerank
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from searchfast.db import connect, load_items  # noqa: E402
from searchfast.evaluation import EVAL_DIR, load_queries  # noqa: E402
from searchfast.search import render_document  # noqa: E402
from searchfast.systems import Runner  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--depth", type=int, default=10)
    ap.add_argument("--no-rerank", action="store_true")
    args = ap.parse_args()
    queries = load_queries()
    with connect() as conn:
        runner = Runner(conn, rerank=not args.no_rerank)
        systems = runner.available()
        print("Системы:", ", ".join(systems))
        pool: dict[str, list[str]] = {}
        sizes = []
        for i, q in enumerate(queries, 1):
            keys: list[str] = []
            for s in systems:
                ranked, _ = runner.run(s, q["text"], args.depth)
                keys += [k for k in ranked if k not in keys]
            random.Random(q["id"]).shuffle(keys)
            pool[q["id"]] = keys
            sizes.append(len(keys))
            if i % 10 == 0:
                print(f"  {i}/{len(queries)} запросов, в среднем {sum(sizes) / len(sizes):.1f} кандидатов")

        items, _ = load_items(conn)
        by_pid = {int(it.id[1:]): it for it in items}
        products = {}
        needed = {k for ks in pool.values() for k in ks}
        for pid, key in runner.keys.items():
            if key not in needed or pid not in by_pid:
                continue
            it = by_pid[pid]
            offers = sorted(it.offers, key=lambda o: o.price)
            products[key] = {
                "title": it.title, "brand": it.brand, "category": it.category,
                "specs": render_document("", None, None, it.category, it.attrs).split(". ", 2)[-1]
                if it.attrs else "",
                "price": offers[0].price if offers else None,
                "url": offers[0].url if offers else None,
                "suppliers": sorted({o.supplier for o in offers}),
            }
    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    (EVAL_DIR / "pool.json").write_text(json.dumps({"depth": args.depth, "systems": systems, "pool": pool},
                                                   ensure_ascii=False, indent=1), encoding="utf-8")
    (EVAL_DIR / "products.json").write_text(json.dumps(products, ensure_ascii=False, indent=1), encoding="utf-8")
    total = sum(sizes)
    print(f"Готово: {len(pool)} запросов, {total} пар для разметки (в среднем {total / len(pool):.1f} на запрос)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
