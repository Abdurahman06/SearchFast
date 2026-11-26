"""Точность извлечения ТТХ (глава 3): экстрактор на правилах против эталонной разметки.

    python -X utf8 tools/eval_extraction.py

Два варианта эталона:
  * «по тексту» — положительные слоты только с источником text; слоты, известные лишь из
    знаний о модели (knowledge), из оценки исключаются;
  * «полный»    — положительные слоты text + knowledge.
Совпадение: числа — после перевода в базовую единицу с допуском 1 %; enum — код; множества — равенство.
Неверное значение = FP + FN (стандарт для задач заполнения слотов).
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from searchfast.dictionary import attribute, category, unit  # noqa: E402
from searchfast.evaluation import EVAL_DIR  # noqa: E402
from searchfast.extract_rules import CONF_IMPLIED, extract  # noqa: E402
from searchfast.units import to_base  # noqa: E402

EX = EVAL_DIR / "extraction"
TOL = 0.01


def gold_value(code: str, v):
    """Значение эталона (в единице схемы) → внутреннее представление экстрактора."""
    a = attribute(code)
    if v is None:
        return None
    if a.data_type == "number":
        return to_base(float(v), unit(a.display_unit))
    if a.data_type == "integer":
        return float(v)
    if a.data_type == "boolean":
        return bool(v)
    if a.data_type == "enum":
        if a.is_multi:
            return tuple(sorted(v if isinstance(v, list) else [v]))
        return v[0] if isinstance(v, list) and len(v) == 1 else v
    return str(v)


def same(code: str, g, p) -> bool:
    if isinstance(g, bool) or isinstance(p, bool):
        return isinstance(g, bool) and isinstance(p, bool) and g == p
    if isinstance(g, float) and isinstance(p, float):
        return abs(g - p) <= TOL * max(abs(g), abs(p), 1e-12)
    if code == "poe_standard":
        # «PoE+» одни записывают как {802.3at}, другие как {802.3af, 802.3at} (обратная совместимость):
        # сравниваем старший поддерживаемый стандарт
        a = attribute(code)
        top = lambda v: max(a.enum(x).ord for x in (v if isinstance(v, tuple) else (v,)))
        return top(g) == top(p)
    if attribute(code).is_multi:
        return set(g if isinstance(g, tuple) else (g,)) == set(p if isinstance(p, tuple) else (p,))
    return g == p


def prf(c: dict) -> tuple[float, float, float]:
    p = c["tp"] / (c["tp"] + c["fp"]) if c["tp"] + c["fp"] else 0.0
    r = c["tp"] / (c["tp"] + c["fn"]) if c["tp"] + c["fn"] else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return p, r, f


def load_gold(files) -> dict:
    gold = {}
    for f in files:
        if f.exists():
            gold.update(json.loads(f.read_text(encoding="utf-8"))["items"])
    return gold


def main() -> int:
    items = {}
    for p in sorted(EX.glob("batch_[0-9]*.json")):
        for it in json.loads(p.read_text(encoding="utf-8"))["items"]:
            items[it["id"]] = it
    gold = load_gold(sorted(EX.glob("out_[0-9]*.json")))
    missing = [i for i in items if i not in gold]
    print(f"Товаров в выборке: {len(items)}, размечено: {len(items) - len(missing)}")
    if missing:
        print("  нет разметки для", len(missing), "товаров — оцениваются только размеченные")

    variants = ("text", "full")
    counts = {v: defaultdict(lambda: {"tp": 0, "fp": 0, "fn": 0}) for v in variants}
    errors = []
    src_stats = defaultdict(int)
    for iid, it in items.items():
        if iid not in gold:
            continue
        cat = it["category"]
        preds = {e.code: e for e in extract(it["text"], cat)}
        for ca in category(cat).attributes:
            code = ca.attribute
            gs = gold[iid].get(code, {"v": None, "s": None})
            g = gold_value(code, gs.get("v"))
            src = gs.get("s")
            src_stats[src or "null"] += 1
            pe = preds.get(code)
            p = pe.value if pe else None
            if isinstance(p, tuple):
                p = tuple(sorted(p))
            for var in variants:
                if var == "text" and src == "knowledge":
                    continue                              # известно только из знаний — в строгой оценке не участвует
                keys = (("all", "all"), ("cat", cat), ("attr", f"{cat}.{code}"))
                if g is not None:
                    if p is None:
                        outcome = "fn"
                    elif same(code, g, p):
                        outcome = "tp"
                    else:
                        outcome = "wrong"
                elif p is not None:
                    outcome = "fp"
                else:
                    outcome = None
                for k in keys:
                    c = counts[var][k]
                    if outcome == "tp":
                        c["tp"] += 1
                    elif outcome == "fn":
                        c["fn"] += 1
                    elif outcome == "fp":
                        c["fp"] += 1
                    elif outcome == "wrong":
                        c["fp"] += 1
                        c["fn"] += 1
                if var == "full" and outcome in ("fn", "fp", "wrong"):
                    errors.append({"id": iid, "category": cat, "attr": code, "type": outcome,
                                   "gold": gs.get("v"), "gold_source": src, "pred": p,
                                   "implied": bool(pe and pe.confidence <= CONF_IMPLIED),
                                   "evidence": pe.evidence if pe else None, "text": it["text"][:300]})

    print(f"Слоты эталона по источнику: {dict(src_stats)}\n")
    report = {}
    for var, title in (("text", "Эталон «по тексту» (без знаний о моделях)"), ("full", "Эталон «полный» (текст + знания)")):
        c = counts[var]
        p, r, f = prf(c[("all", "all")])
        attrs = [k for k in c if k[0] == "attr" and c[k]["tp"] + c[k]["fn"] > 0]
        macro = sum(prf(c[k])[2] for k in attrs) / len(attrs) if attrs else 0.0
        print(f"{title}:  P = {p:.3f}  R = {r:.3f}  F1 = {f:.3f}  (macro-F1 по атрибутам = {macro:.3f})")
        report[var] = {"micro": {"precision": p, "recall": r, "f1": f, **c[("all", "all")]}, "macro_f1": macro,
                       "by_category": {}, "by_attribute": {}}
        for k in sorted(c):
            if k[0] == "cat":
                pp, rr, ff = prf(c[k])
                report[var]["by_category"][k[1]] = {"precision": pp, "recall": rr, "f1": ff, **c[k]}
            if k[0] == "attr":
                pp, rr, ff = prf(c[k])
                report[var]["by_attribute"][k[1]] = {"precision": pp, "recall": rr, "f1": ff, **c[k]}

    print("\nПо категориям (полный эталон):")
    print(f"  {'категория':22} {'P':>6} {'R':>6} {'F1':>6}   (TP/FP/FN)")
    for cat, m in report["full"]["by_category"].items():
        print(f"  {category(cat).name_ru:22} {m['precision']:6.3f} {m['recall']:6.3f} {m['f1']:6.3f}   "
              f"({m['tp']}/{m['fp']}/{m['fn']})")
    print("\nПо атрибутам (полный эталон, где есть положительные слоты):")
    for k, m in sorted(report["full"]["by_attribute"].items(), key=lambda x: x[1]["f1"]):
        if m["tp"] + m["fn"] == 0:
            continue
        print(f"  {k:40} P={m['precision']:.2f} R={m['recall']:.2f} F1={m['f1']:.2f}  ({m['tp']}/{m['fp']}/{m['fn']})")

    (EX / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    (EX / "errors.json").write_text(json.dumps(errors, ensure_ascii=False, indent=1), encoding="utf-8")
    kinds = defaultdict(int)
    for e in errors:
        kinds[e["type"]] += 1
    print(f"\nОшибок (полный эталон): {dict(kinds)} → data/eval/extraction/errors.json")

    # согласованность разметчиков на контрольных товарах
    dbl = EX / "out_double.json"
    if dbl.exists():
        other = json.loads(dbl.read_text(encoding="utf-8"))["items"]
        agree = both_null = total = present_disagree = 0
        for iid, attrs in other.items():
            if iid not in gold:
                continue
            cat = items[iid]["category"]
            for ca in category(cat).attributes:
                a = gold_value(ca.attribute, gold[iid].get(ca.attribute, {}).get("v"))
                b = gold_value(ca.attribute, attrs.get(ca.attribute, {}).get("v"))
                total += 1
                if a is None and b is None:
                    both_null += 1
                    agree += 1
                elif a is not None and b is not None and same(ca.attribute, a, b):
                    agree += 1
                elif (a is None) != (b is None):
                    present_disagree += 1
        nonnull = total - both_null
        val_agree = agree - both_null
        print(f"\nСогласованность разметчиков: {len(other)} товаров, {total} слотов: "
              f"совпадение {agree / total:.1%}; среди слотов, где хотя бы один указал значение, — "
              f"{val_agree / nonnull:.1%} (расхождений «есть/нет значения»: {present_disagree})")
        report["agreement"] = {"slots": total, "agreement": agree / total, "value_agreement": val_agree / nonnull}
        (EX / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
