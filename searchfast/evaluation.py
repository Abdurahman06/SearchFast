"""Оценка качества поиска (глава 3): эталонные запросы, пул кандидатов, метрики.

Разметка хранится в data/eval/qrels.json по устойчивому ключу товара
(бренд + артикул производителя или магазин + его артикул), поэтому
переживает пересоздание базы. Шкала релевантности:
    3 — именно то, что искали (точное совпадение / идеально подходит)
    2 — подходит (можно купить вместо искомого)
    1 — частично (та же категория, но не выполнено важное условие)
    0 — не подходит
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Sequence

ROOT = Path(__file__).resolve().parent.parent
EVAL_DIR = ROOT / "data" / "eval"
QUERY_TYPES = ("sku", "exact_spec", "semantic", "typo", "mixed")
RELEVANT_FROM = 2          # для Precision/Recall/MRR релевантным считается оценка ≥ 2


# ------------------------------------------------------------------ устойчивые ключи товаров

def product_keys(conn) -> dict[int, str]:
    """product_id → устойчивый ключ."""
    out: dict[int, str] = {}
    for pid, brand, mpn, sup, sku in conn.execute(
            """SELECT p.id, lower(coalesce(b.name, '')), p.mpn_norm, min(s.code), min(si.supplier_sku)
               FROM product p LEFT JOIN brand b ON b.id = p.brand_id
               JOIN supplier_item si ON si.product_id = p.id JOIN supplier s ON s.id = si.supplier_id
               GROUP BY p.id, b.name, p.mpn_norm""").fetchall():
        out[pid] = f"mpn:{brand}:{mpn}" if mpn else f"sku:{sup}:{sku}"
    return out


# ------------------------------------------------------------------ файлы эталона

def load_queries(path: Path | None = None) -> list[dict]:
    return json.loads((path or EVAL_DIR / "queries.json").read_text(encoding="utf-8"))["queries"]


def load_qrels(path: Path | None = None) -> dict[str, dict[str, int]]:
    """query_id → {ключ товара → оценка}."""
    p = path or EVAL_DIR / "qrels.json"
    if not p.exists():
        return {}
    return {q: {k: int(v["grade"]) for k, v in items.items()}
            for q, items in json.loads(p.read_text(encoding="utf-8"))["qrels"].items()}


def save_judgment(query_id: str, key: str, grade: int, annotator: str, path: Path | None = None) -> None:
    if grade not in (0, 1, 2, 3):
        raise ValueError("оценка должна быть 0..3")
    p = path or EVAL_DIR / "qrels.json"
    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"qrels": {}}
    data["qrels"].setdefault(query_id, {})[key] = {
        "grade": grade, "annotator": annotator, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)          # атомарная запись: разметка не потеряется при сбое


# ------------------------------------------------------------------ метрики

def dcg(grades: Sequence[int], k: int) -> float:
    return sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(grades[:k]))


def ndcg(ranked: Sequence[str], qrels: dict[str, int], k: int) -> float:
    """NDCG@k с градуированной релевантностью; неразмеченные товары считаются 0."""
    gains = [qrels.get(key, 0) for key in ranked]
    ideal = sorted(qrels.values(), reverse=True)
    idcg = dcg(ideal, k)
    return dcg(gains, k) / idcg if idcg > 0 else 0.0


def mrr(ranked: Sequence[str], qrels: dict[str, int], k: int) -> float:
    for i, key in enumerate(ranked[:k]):
        if qrels.get(key, 0) >= RELEVANT_FROM:
            return 1.0 / (i + 1)
    return 0.0


def precision(ranked: Sequence[str], qrels: dict[str, int], k: int) -> float:
    return sum(1 for key in ranked[:k] if qrels.get(key, 0) >= RELEVANT_FROM) / k


def recall(ranked: Sequence[str], qrels: dict[str, int], k: int) -> float:
    rel = {key for key, g in qrels.items() if g >= RELEVANT_FROM}
    return len(rel & set(ranked[:k])) / len(rel) if rel else 0.0


METRICS: dict[str, Callable[[Sequence[str], dict[str, int], int], float]] = {
    "ndcg": ndcg, "mrr": mrr, "precision": precision, "recall": recall}


def bootstrap_ci(values: Sequence[float], n: int = 2000, seed: int = 42) -> tuple[float, float]:
    """95% доверительный интервал среднего (перцентильный bootstrap)."""
    if not values:
        return (0.0, 0.0)
    rnd = random.Random(seed)
    m = len(values)
    means = sorted(sum(values[rnd.randrange(m)] for _ in range(m)) / m for _ in range(n))
    return means[int(0.025 * n)], means[int(0.975 * n) - 1]


def paired_bootstrap_p(a: Sequence[float], b: Sequence[float], n: int = 5000, seed: int = 42) -> float:
    """Односторонний p: вероятность, что система B не лучше A (по разностям на тех же запросах)."""
    diffs = [y - x for x, y in zip(a, b)]
    if not diffs:
        return 1.0
    rnd = random.Random(seed)
    m = len(diffs)
    worse = sum(1 for _ in range(n) if sum(diffs[rnd.randrange(m)] for _ in range(m)) <= 0)
    return worse / n


@dataclass
class SystemScores:
    system: str
    per_query: dict[str, dict[str, float]]          # query_id → {"ndcg@10": ..}

    def mean(self, metric: str, query_ids: Iterable[str] | None = None) -> float:
        ids = list(query_ids) if query_ids is not None else list(self.per_query)
        vals = [self.per_query[q][metric] for q in ids if q in self.per_query]
        return sum(vals) / len(vals) if vals else 0.0


def score_run(system: str, run: dict[str, list[str]], qrels: dict[str, dict[str, int]],
              cutoffs: dict[str, int] | None = None) -> SystemScores:
    """run: query_id → ранжированный список ключей. Оцениваются только размеченные запросы."""
    cutoffs = cutoffs or {"ndcg": 10, "mrr": 10, "precision": 5, "recall": 20}
    per: dict[str, dict[str, float]] = {}
    for qid, ranked in run.items():
        qr = qrels.get(qid)
        if not qr:
            continue
        per[qid] = {f"{m}@{k}": METRICS[m](ranked, qr, k) for m, k in cutoffs.items()}
    return SystemScores(system, per)


# ------------------------------------------------------------------ согласованность разметчиков

def cohen_kappa(a: Sequence[int], b: Sequence[int], labels: Sequence[int] = (0, 1, 2, 3),
                weights: str | None = "quadratic") -> float:
    """Каппа Коэна; weights='quadratic' — взвешенная (расхождение 0↔3 хуже, чем 2↔3), None — обычная."""
    if len(a) != len(b) or not a:
        raise ValueError("нужны две непустые последовательности одной длины")
    n, k = len(a), len(labels)
    idx = {lab: i for i, lab in enumerate(labels)}
    obs = [[0.0] * k for _ in range(k)]
    for x, y in zip(a, b):
        obs[idx[x]][idx[y]] += 1
    ra = [sum(obs[i]) for i in range(k)]
    cb = [sum(obs[i][j] for i in range(k)) for j in range(k)]

    def w(i: int, j: int) -> float:
        if weights == "quadratic":
            return ((i - j) / (k - 1)) ** 2
        return 0.0 if i == j else 1.0

    po = sum(w(i, j) * obs[i][j] for i in range(k) for j in range(k)) / n
    pe = sum(w(i, j) * ra[i] * cb[j] for i in range(k) for j in range(k)) / (n * n)
    return 1.0 - po / pe if pe > 0 else 1.0
