"""Сборка эталона из результатов разметчиков и расчёт согласованности.

    python -X utf8 tools/merge_annotations.py

* out_1..out_5.json → data/eval/qrels.json (основная разметка);
* out_double.json — контрольная разметка 15 запросов вторым разметчиком:
  взвешенная каппа Коэна, доля точных совпадений, каппа для бинарной релевантности (≥ 2);
* data/eval/spotcheck.json — 50 случайных оценок (поровну по 0–3) для проверки человеком.
"""

from __future__ import annotations

import json
import random
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from searchfast.evaluation import EVAL_DIR, cohen_kappa  # noqa: E402

ANN = EVAL_DIR / "annotation"


def main() -> int:
    pool = json.loads((EVAL_DIR / "pool.json").read_text(encoding="utf-8"))["pool"]
    qrels: dict = {}
    reasons: dict = {}
    for i in range(1, 6):
        p = ANN / f"out_{i}.json"
        if not p.exists():
            print(f"нет {p.name} — разметчик {i} ещё не закончил")
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        for qid, items in d["judgments"].items():
            for key, j in items.items():
                if key not in pool.get(qid, []):
                    print(f"  ! {p.name}: {qid}/{key} нет в пуле — пропущено")
                    continue
                qrels.setdefault(qid, {})[key] = {"grade": int(j["g"]), "annotator": d["annotator"],
                                                  "reason": j.get("r", "")}
                reasons[(qid, key)] = j.get("r", "")
    total = sum(len(v) for v in pool.values())
    done = sum(len(v) for v in qrels.values())
    full = sum(1 for q, ks in pool.items() if all(k in qrels.get(q, {}) for k in ks))
    (EVAL_DIR / "qrels.json").write_text(json.dumps(
        {"_note": "Эталон размечен ИИ-разметчиками по data/eval/annotation/GUIDELINES.md вслепую "
                  "(без сведений о системах и их выдаче), на исходных текстах магазинов.",
         "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "qrels": qrels},
        ensure_ascii=False, indent=1), encoding="utf-8")
    dist = Counter(j["grade"] for v in qrels.values() for j in v.values())
    print(f"Эталон: {done} из {total} пар, полностью размечено запросов {full} из {len(pool)}")
    print("Распределение оценок:", dict(sorted(dist.items())))

    dbl = ANN / "out_double.json"
    report = {}
    if dbl.exists():
        d = json.loads(dbl.read_text(encoding="utf-8"))
        a, b = [], []
        for qid, items in d["judgments"].items():
            for key, j in items.items():
                if key in qrels.get(qid, {}):
                    a.append(qrels[qid][key]["grade"])
                    b.append(int(j["g"]))
        if a:
            exact = sum(x == y for x, y in zip(a, b)) / len(a)
            within1 = sum(abs(x - y) <= 1 for x, y in zip(a, b)) / len(a)
            report = {
                "pairs": len(a),
                "kappa_quadratic": cohen_kappa(a, b),
                "kappa_binary_relevant": cohen_kappa([int(x >= 2) for x in a], [int(y >= 2) for y in b],
                                                     labels=(0, 1), weights=None),
                "exact_agreement": exact, "within_one": within1,
            }
            print(f"\nСогласованность разметчиков на {len(a)} парах (15 запросов):")
            print(f"  взвешенная каппа Коэна  = {report['kappa_quadratic']:.3f}")
            print(f"  каппа (релевантно ≥ 2)  = {report['kappa_binary_relevant']:.3f}")
            print(f"  точное совпадение       = {exact:.1%}, расхождение не больше 1 балла = {within1:.1%}")
            (EVAL_DIR / "agreement.json").write_text(json.dumps(report, ensure_ascii=False, indent=1),
                                                     encoding="utf-8")

    # выборка для проверки человеком: по 12–13 оценок каждого уровня
    rnd = random.Random(2026)
    by_grade: dict[int, list] = {}
    for qid, items in qrels.items():
        for key, j in items.items():
            by_grade.setdefault(j["grade"], []).append((qid, key))
    sample = []
    for g in sorted(by_grade):
        sample += rnd.sample(by_grade[g], min(13 if g < 2 else 12, len(by_grade[g])))
    rnd.shuffle(sample)
    (EVAL_DIR / "spotcheck.json").write_text(json.dumps(
        {"items": [{"qid": q, "key": k, "grade": qrels[q][k]["grade"], "reason": qrels[q][k]["reason"]}
                   for q, k in sample]}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nВыборка для проверки человеком: {len(sample)} оценок → data/eval/spotcheck.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
