"""Многокритериальный выбор: TOPSIS, Парето, веса по энтропии, чувствительность.

Матрица решений: строки — альтернативы (товары), столбцы — критерии.
None в матрице — значение неизвестно; обработка задаётся missing_policy:
    worst             — подставить худшее значение столбца (по умолчанию)
    exclude_item      — альтернатива с пропуском не ранжируется
    exclude_criterion — критерий с пропуском исключается, веса перенормируются
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence

Matrix = Sequence[Sequence[float | None]]


@dataclass(frozen=True)
class Criterion:
    code: str
    kind: str          # 'benefit' — больше лучше, 'cost' — меньше лучше
    weight: float

    def __post_init__(self) -> None:
        if self.kind not in ("benefit", "cost"):
            raise ValueError(f"{self.code}: kind должен быть benefit или cost")
        if self.weight < 0:
            raise ValueError(f"{self.code}: вес не может быть отрицательным")


@dataclass
class TopsisResult:
    closeness: list[float | None]          # C* ∈ [0, 1]; None — альтернатива не ранжировалась
    d_plus: list[float | None]
    d_minus: list[float | None]
    rank: list[int | None]                 # 1 — лучшая
    weights: dict[str, float]              # фактически использованные (после перенормировки)
    weighted: list[list[float] | None]     # v_ij — для отчёта и приложения к диплому
    ideal: list[float] = field(default_factory=list)
    anti_ideal: list[float] = field(default_factory=list)
    dropped_criteria: list[str] = field(default_factory=list)
    imputed: list[tuple[int, str]] = field(default_factory=list)   # (строка, критерий)


def _normalize_weights(criteria: Sequence[Criterion]) -> list[float]:
    total = sum(c.weight for c in criteria)
    if total <= 0:
        raise ValueError("сумма весов должна быть положительной")
    return [c.weight / total for c in criteria]


def prepare(matrix: Matrix, criteria: Sequence[Criterion], missing: str = "worst",
            worst: dict[str, float] | None = None
            ) -> tuple[list[list[float]], list[int], list[Criterion], list[str], list[tuple[int, str]]]:
    """Обработка пропусков. Возвращает (матрица без None, индексы оставшихся
    строк, оставшиеся критерии, исключённые критерии, подставленные ячейки).
    worst — известное заранее худшее значение критерия (для «да/нет» это «нет»);
    без него берётся худшее среди известных значений столбца."""
    if missing not in ("worst", "exclude_item", "exclude_criterion"):
        raise ValueError(f"неизвестная политика пропусков {missing}")
    n = len(criteria)
    rows = [list(r) for r in matrix]
    for r in rows:
        if len(r) != n:
            raise ValueError("число столбцов матрицы не совпадает с числом критериев")

    dropped: list[str] = []
    keep_cols = list(range(n))
    # критерий без единого известного значения бесполезен при любой политике
    for j in range(n):
        if all(r[j] is None for r in rows):
            dropped.append(criteria[j].code)
    if missing == "exclude_criterion":
        dropped += [criteria[j].code for j in range(n)
                    if criteria[j].code not in dropped and any(r[j] is None for r in rows)]
    keep_cols = [j for j in range(n) if criteria[j].code not in dropped]
    crit = [criteria[j] for j in keep_cols]
    rows = [[r[j] for j in keep_cols] for r in rows]

    keep_rows = list(range(len(rows)))
    if missing == "exclude_item":
        keep_rows = [i for i, r in enumerate(rows) if all(v is not None for v in r)]

    imputed: list[tuple[int, str]] = []
    out: list[list[float]] = []
    for i in keep_rows:
        out.append([])
        for j, c in enumerate(crit):
            v = rows[i][j]
            if v is None:
                if worst and c.code in worst:
                    v = worst[c.code]
                else:
                    known = [r[j] for r in rows if r[j] is not None]
                    v = min(known) if c.kind == "benefit" else max(known)
                imputed.append((i, c.code))
            out[-1].append(float(v))
    return out, keep_rows, crit, dropped, imputed


def topsis(matrix: Matrix, criteria: Sequence[Criterion], missing: str = "worst",
           worst: dict[str, float] | None = None) -> TopsisResult:
    m_total = len(matrix)
    data, keep_rows, crit, dropped, imputed = prepare(matrix, criteria, missing, worst)
    res = TopsisResult([None] * m_total, [None] * m_total, [None] * m_total, [None] * m_total,
                       {}, [None] * m_total, dropped_criteria=dropped, imputed=imputed)
    if not data or not crit:
        return res

    w = _normalize_weights(crit)
    res.weights = {c.code: wi for c, wi in zip(crit, w)}
    n = len(crit)

    # 1. векторная нормализация  2. взвешивание
    norms = [math.sqrt(sum(row[j] ** 2 for row in data)) for j in range(n)]
    v = [[(row[j] / norms[j] if norms[j] > 0 else 0.0) * w[j] for j in range(n)] for row in data]

    # 3. идеальное и антиидеальное решения
    ideal, anti = [], []
    for j, c in enumerate(crit):
        col = [row[j] for row in v]
        best, worst = (max(col), min(col)) if c.kind == "benefit" else (min(col), max(col))
        ideal.append(best)
        anti.append(worst)
    res.ideal, res.anti_ideal = ideal, anti

    # 4. расстояния  5. коэффициент близости
    scores: list[tuple[int, float]] = []
    for k, row in enumerate(v):
        dp = math.sqrt(sum((row[j] - ideal[j]) ** 2 for j in range(n)))
        dm = math.sqrt(sum((row[j] - anti[j]) ** 2 for j in range(n)))
        # все альтернативы одинаковы по всем критериям → идеал совпадает с антиидеалом
        c_star = dm / (dp + dm) if dp + dm > 0 else 0.5
        i = keep_rows[k]
        res.d_plus[i], res.d_minus[i], res.closeness[i] = dp, dm, c_star
        res.weighted[i] = row
        scores.append((i, c_star))

    for r, (i, _) in enumerate(sorted(scores, key=lambda t: (-t[1], t[0])), start=1):
        res.rank[i] = r
    return res


def dominates(a: Sequence[float], b: Sequence[float], kinds: Sequence[str]) -> bool:
    """a доминирует b: не хуже по всем критериям и строго лучше хотя бы по одному."""
    better = False
    for x, y, k in zip(a, b, kinds):
        if k == "cost":
            x, y = -x, -y
        if x < y:
            return False
        if x > y:
            better = True
    return better


def pareto(matrix: Sequence[Sequence[float]], kinds: Sequence[str]) -> list[list[int]]:
    """Для каждой альтернативы — список индексов тех, кто её доминирует.
    Пустой список — альтернатива Парето-оптимальна."""
    return [[j for j in range(len(matrix)) if j != i and dominates(matrix[j], matrix[i], kinds)]
            for i in range(len(matrix))]


def entropy_weights(matrix: Sequence[Sequence[float]], codes: Sequence[str]) -> dict[str, float]:
    """Объективные веса по методу энтропии: чем сильнее альтернативы различаются
    по критерию, тем больше его вес. Пропусков в матрице быть не должно."""
    m, n = len(matrix), len(codes)
    if m < 2:
        return {c: 1.0 / n for c in codes}
    k = 1.0 / math.log(m)
    d = []
    for j in range(n):
        col = [row[j] for row in matrix]
        lo = min(col)
        if lo <= 0:                                  # сдвиг в положительную область
            col = [x - lo + 1e-9 for x in col]
        s = sum(col)
        e = -k * sum((x / s) * math.log(x / s) for x in col if x > 0)
        d.append(max(0.0, 1.0 - e))
    total = sum(d)
    if total <= 1e-12:
        return {c: 1.0 / n for c in codes}
    return {c: dj / total for c, dj in zip(codes, d)}


@dataclass
class SensitivityPoint:
    criterion: str
    delta: float              # относительное изменение веса, например +0.2
    leader: int | None        # индекс лучшей альтернативы
    leader_changed: bool
    ranking: list[int]        # индексы в порядке убывания C*


def sensitivity(matrix: Matrix, criteria: Sequence[Criterion], missing: str = "worst",
                deltas: Sequence[float] = (-0.2, -0.1, 0.1, 0.2)) -> tuple[float, list[SensitivityPoint]]:
    """Меняет вес каждого критерия на delta (остальные перенормируются) и
    проверяет, меняется ли лидер. Возвращает (доля устойчивых сценариев, точки)."""
    def ranking(res: TopsisResult) -> list[int]:
        ranked = [(r, i) for i, r in enumerate(res.rank) if r is not None]
        return [i for _, i in sorted(ranked)]

    base = ranking(topsis(matrix, criteria, missing))
    base_leader = base[0] if base else None
    points: list[SensitivityPoint] = []
    for j, c in enumerate(criteria):
        for dl in deltas:
            changed = [Criterion(x.code, x.kind, x.weight * (1 + dl) if k == j else x.weight)
                       for k, x in enumerate(criteria)]
            order = ranking(topsis(matrix, changed, missing))
            leader = order[0] if order else None
            points.append(SensitivityPoint(c.code, dl, leader, leader != base_leader, order))
    stable = sum(1 for p in points if not p.leader_changed)
    return (stable / len(points) if points else 1.0), points
