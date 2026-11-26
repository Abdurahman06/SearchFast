"""Точность подбора аналогов: вердикты системы против экспертной (ИИ) разметки.

    python -X utf8 tools/analog_eval_score.py
"""

from __future__ import annotations

import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from searchfast.evaluation import EVAL_DIR, cohen_kappa  # noqa: E402

D = EVAL_DIR / "analogs"
SYS = ("compatible", "needs_check", "incompatible")
GOLD = ("yes", "partial", "no", "unclear")
SYS_RU = {"compatible": "совместим", "needs_check": "уточнить", "incompatible": "несовместим"}
GOLD_RU = {"yes": "можно", "partial": "с оговорками", "no": "нельзя", "unclear": "неясно"}


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def main() -> int:
    sysd = json.loads((D / "system.json").read_text(encoding="utf-8"))
    verdicts, sizes = sysd["verdicts"], sysd["group_sizes"]
    gold = {}
    for i in (1, 2, 3):
        p = D / f"out_{i}.json"
        if p.exists():
            gold.update({k: v["l"] for k, v in json.loads(p.read_text(encoding="utf-8"))["labels"].items()})
    pairs = [p for p in verdicts if p in gold]
    print(f"Пар размечено: {len(pairs)} из {len(verdicts)}\n")

    cm = Counter((verdicts[p]["status"], gold[p]) for p in pairs)
    print("Матрица (строки — система, столбцы — эталон):")
    print(f"  {'':14}" + "".join(f"{GOLD_RU[g]:>14}" for g in GOLD) + f"{'всего':>8}")
    for s in SYS:
        row = [cm[(s, g)] for g in GOLD]
        print(f"  {SYS_RU[s]:14}" + "".join(f"{x:>14}" for x in row) + f"{sum(row):>8}")

    comp = [p for p in pairs if verdicts[p]["status"] == "compatible"]
    n = len(comp)
    yes = sum(gold[p] == "yes" for p in comp)
    ok = sum(gold[p] in ("yes", "partial") for p in comp)
    bad = sum(gold[p] == "no" for p in comp)
    report = {"pairs": len(pairs), "confusion": {f"{s}|{g}": cm[(s, g)] for s in SYS for g in GOLD}}
    print(f"\nВердикт «совместим» ({n} пар):")
    for name, k in (("точно можно ставить", yes), ("можно, в т.ч. с оговорками", ok), ("ОПАСНАЯ ОШИБКА (нельзя)", bad)):
        lo, hi = wilson(k, n)
        print(f"  {name:30} {k:3}/{n} = {k / n:.1%}   95% ДИ [{lo:.1%}; {hi:.1%}]")
        report[name] = {"k": k, "n": n, "rate": k / n, "ci95": [lo, hi]}

    inc = [p for p in pairs if verdicts[p]["status"] == "incompatible"]
    k = sum(gold[p] == "no" for p in inc)
    lo, hi = wilson(k, len(inc))
    missed = sum(gold[p] == "yes" for p in inc)
    print(f"\nВердикт «несовместим» ({len(inc)} пар): верно отсеяно {k}/{len(inc)} = {k / len(inc):.1%} "
          f"[{lo:.1%}; {hi:.1%}]; упущено подходящих аналогов: {missed}")
    nc = [p for p in pairs if verdicts[p]["status"] == "needs_check"]
    dist = Counter(gold[p] for p in nc)
    print(f"Вердикт «уточнить» ({len(nc)} пар): " + ", ".join(f"{GOLD_RU[g]} {dist[g]}" for g in GOLD))

    # оценка на всю совокупность кандидатов (стратифицированная выборка → веса по размеру групп)
    est = defaultdict(float)
    for orig, groups in sizes.items():
        for s in SYS:
            sample = [p for p in pairs if p.startswith(orig + "||") and verdicts[p]["status"] == s]
            if not sample:
                continue
            for g in GOLD:
                est[(s, g)] += groups[s] * sum(gold[p] == g for p in sample) / len(sample)
    total_yes = sum(est[(s, "yes")] for s in SYS)
    print("\nОценка на всю совокупность кандидатов (с весами групп):")
    for s in SYS:
        share = est[(s, "yes")] / total_yes if total_yes else 0
        print(f"  из всех подходящих замен система отнесла к «{SYS_RU[s]}»: {share:.1%}")
    report["population_share_of_true_analogs"] = {s: (est[(s, "yes")] / total_yes if total_yes else 0) for s in SYS}

    # опасные ошибки — подробно
    print("\nОпасные ошибки (совместим → нельзя):")
    reasons = {}
    for i in (1, 2, 3):
        p = D / f"out_{i}.json"
        if p.exists():
            reasons.update({k: v["r"] for k, v in json.loads(p.read_text(encoding="utf-8"))["labels"].items()})
    for p in comp:
        if gold[p] == "no":
            o, c = p.split("||")
            print(f"  {o[:34]:34} → {c[:34]:34} | {reasons.get(p, '')}")

    dbl = D / "out_double.json"
    if dbl.exists():
        other = {k: v["l"] for k, v in json.loads(dbl.read_text(encoding="utf-8"))["labels"].items()}
        common = [p for p in other if p in gold]
        a = [GOLD.index(gold[p]) for p in common]
        b = [GOLD.index(other[p]) for p in common]
        agree = sum(x == y for x, y in zip(a, b)) / len(common)
        kappa = cohen_kappa(a, b, labels=(0, 1, 2, 3), weights=None)
        print(f"\nСогласованность разметчиков: {len(common)} пар, совпадение {agree:.1%}, каппа Коэна {kappa:.3f}")
        report["agreement"] = {"pairs": len(common), "exact": agree, "kappa": kappa}
    (D / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
