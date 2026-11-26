"""Сборка выборки для оценки подбора аналогов (глава 3).

Случайные оригиналы по категориям → вердикты системы для всех кандидатов категории →
стратифицированная выборка кандидатов из каждой группы (совместим / уточнить / несовместим).
Разметчикам уходят только исходные тексты магазинов; вердикты системы сохраняются отдельно.

    python -X utf8 tools/analog_eval_build.py
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from searchfast.analogs import COMPATIBLE, INCOMPATIBLE, NEEDS_CHECK, best_offer, check_compat  # noqa: E402
from searchfast.db import connect, load_items  # noqa: E402
from searchfast.evaluation import EVAL_DIR, product_keys  # noqa: E402
from searchfast.text import clean_text  # noqa: E402

OUT = EVAL_DIR / "analogs"
ORIGINALS = {"net.switch": 6, "storage.hdd": 5, "cctv.ip_camera": 4, "cctv.nvr": 2, "net.sfp": 2, "cable.twisted_pair": 2}
PER_GROUP = {COMPATIBLE: 8, NEEDS_CHECK: 6, INCOMPATIBLE: 6}


def main() -> int:
    rnd = random.Random(42)
    OUT.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        items, _ = load_items(conn)
        keys = product_keys(conn)
        texts = {}
        for pid, title, desc in conn.execute(
                "SELECT product_id, title, coalesce(description, '') FROM supplier_item WHERE product_id IS NOT NULL "
                "ORDER BY id").fetchall():
            texts.setdefault(pid, clean_text(f"{title}. {desc}")[:600])
    by_cat: dict[str, list] = {}
    for it in items:
        by_cat.setdefault(it.category, []).append(it)

    pairs, system, originals = [], {}, []
    group_sizes = {}
    for cat, n in ORIGINALS.items():
        pool = [it for it in by_cat.get(cat, []) if best_offer(it) is not None and len(it.attrs) >= 2]
        for orig in rnd.sample(pool, min(n, len(pool))):
            opid = int(orig.id[1:])
            verdicts = [check_compat(orig, c) for c in by_cat[cat] if c.id != orig.id]
            groups = {g: [v for v in verdicts if v.status == g] for g in PER_GROUP}
            group_sizes[keys[opid]] = {g: len(v) for g, v in groups.items()}
            originals.append({"key": keys[opid], "category": cat, "text": texts[opid]})
            for g, lst in groups.items():
                for v in rnd.sample(lst, min(PER_GROUP[g], len(lst))):
                    cpid = int(v.item.id[1:])
                    pair_id = f"{keys[opid]}||{keys[cpid]}"
                    system[pair_id] = {"status": v.status,
                                       "problems": [c.message for c in v.problems],
                                       "warnings": [c.message for c in v.warnings]}
                    pairs.append({"pair": pair_id, "original": keys[opid], "candidate": keys[cpid],
                                  "candidate_text": texts[cpid]})

    # пакеты для разметчиков: по оригиналам, кандидаты перемешаны
    by_orig: dict[str, list] = {}
    for p in pairs:
        by_orig.setdefault(p["original"], []).append(p)
    origs = list(by_orig)
    rnd.shuffle(origs)
    orig_info = {o["key"]: o for o in originals}

    def pack(okeys):
        out = []
        for ok in okeys:
            cands = by_orig[ok][:]
            rnd.shuffle(cands)
            out.append({"original_id": ok, "category": orig_info[ok]["category"], "original_text": orig_info[ok]["text"],
                        "candidates": [{"pair": c["pair"], "text": c["candidate_text"]} for c in cands]})
        return {"tasks": out}

    for i in range(3):
        (OUT / f"batch_{i + 1}.json").write_text(json.dumps(pack(origs[i::3]), ensure_ascii=False, indent=1),
                                                 encoding="utf-8")
    (OUT / "batch_double.json").write_text(json.dumps(pack(rnd.sample(origs, 4)), ensure_ascii=False, indent=1),
                                           encoding="utf-8")
    (OUT / "system.json").write_text(json.dumps({"verdicts": system, "group_sizes": group_sizes},
                                                ensure_ascii=False, indent=1), encoding="utf-8")
    from collections import Counter
    print(f"Оригиналов: {len(origs)}, пар: {len(pairs)}", dict(Counter(v['status'] for v in system.values())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
