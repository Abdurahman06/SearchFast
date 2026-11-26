"""Подбор аналогов: проверка совместимости по критичным ТТХ и ранжирование.

Вердикт по каждому кандидату:
    compatible    — все критичные ТТХ известны и удовлетворяют правилам;
    needs_check   — нарушений нет, но часть критичных ТТХ неизвестна
                    (у кандидата или у оригинала) — «уточнить у поставщика»;
    incompatible  — хотя бы одно критичное правило нарушено.

«Совместим» означает только «совместим по критичным ТТХ, известным системе».
Неизвестное никогда не считается совместимым.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Iterable, Sequence

from .dictionary import Attribute, attribute, brand_tier_ord, category
from .mcda import Criterion, TopsisResult, pareto, prepare, topsis
from .units import format_value

Value = float | bool | str | tuple[str, ...]

COMPATIBLE, NEEDS_CHECK, INCOMPATIBLE = "compatible", "needs_check", "incompatible"
OK, FAIL, UNKNOWN_CANDIDATE, UNKNOWN_ORIGINAL = "ok", "fail", "unknown_candidate", "unknown_original"

NUM_RTOL = 0.005        # допуск сравнения чисел «равно»: 0,5 %
FRESH_DAYS = 7          # цена старше — не участвует в выборе (правило прототипа)


@dataclass(frozen=True)
class Offer:
    supplier: str
    price: float
    currency: str = "RUB"
    stock_status: str = "unknown"          # in_stock / low / on_order / out_of_stock / unknown
    lead_time_days: int | None = None
    warranty_months: int | None = None
    checked_at: datetime | None = None
    url: str | None = None


@dataclass
class Item:
    id: str
    category: str
    title: str
    attrs: dict[str, Value]
    brand: str | None = None
    brand_tier: str | None = None           # noname / factory / a_brand
    offers: list[Offer] = field(default_factory=list)


@dataclass(frozen=True)
class Check:
    code: str
    rule: str
    critical: bool
    status: str
    original: Value | None
    candidate: Value | None
    message: str


@dataclass
class Verdict:
    item: Item
    status: str
    checks: list[Check]
    offer: Offer | None = None             # лучшее доступное предложение
    closeness: float | None = None
    rank: int | None = None
    dominated_by: list[str] = field(default_factory=list)
    imputed: list[str] = field(default_factory=list)

    @property
    def problems(self) -> list[Check]:
        return [c for c in self.checks if c.critical and c.status != OK]

    @property
    def warnings(self) -> list[Check]:
        return [c for c in self.checks if not c.critical and c.status == FAIL]


# ------------------------------------------------------------------ сравнение значений

def _as_set(v: Value) -> set[str]:
    return set(v) if isinstance(v, tuple) else {str(v)}


def _ordinal(a: Attribute, v: Value) -> float:
    """Число для сравнения «не хуже»: числа как есть, bool → 0/1, enum → ord (для множеств — max)."""
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    ords = []
    for code in _as_set(v):
        ev = a.enum(code)
        if ev is None or ev.ord is None:
            raise ValueError(f"{a.code}: у значения {code} нет порядка ord")
        ords.append(float(ev.ord))
    return max(ords)


def _equal(a: Attribute, x: Value, y: Value) -> bool:
    if isinstance(x, bool) or isinstance(y, bool):
        return bool(x) == bool(y) and type(x) is type(y)
    if isinstance(x, (int, float)) and isinstance(y, (int, float)):
        return abs(x - y) <= NUM_RTOL * max(abs(x), abs(y), 1e-12)
    if a.is_multi:
        return _as_set(x) == _as_set(y)
    return x == y


def _show(code: str, v: Value | None) -> str:
    if v is None:
        return "неизвестно"
    a = attribute(code)
    if isinstance(v, bool):
        return "да" if v else "нет"
    if isinstance(v, (int, float)):
        if a.data_type == "integer":
            return f"{int(v)}"
        return format_value(code, float(v))
    labels = [(a.enum(c).label_ru if a.enum(c) else c) for c in sorted(_as_set(v))]
    return ", ".join(labels)


def _check(code: str, rule: str, critical: bool, orig: Value | None, cand: Value | None) -> Check:
    a = attribute(code)
    name = a.name_ru
    if orig is None:
        return Check(code, rule, critical, UNKNOWN_ORIGINAL, orig, cand,
                     f"{name}: у оригинала не указано — сверить вручную")
    if cand is None:
        return Check(code, rule, critical, UNKNOWN_CANDIDATE, orig, cand,
                     f"{name}: у аналога не указано (нужно {_show(code, orig)}) — уточнить у поставщика")
    if rule == "equal":
        ok = _equal(a, orig, cand)
        msg = f"{name}: {_show(code, cand)}" + ("" if ok else f" ≠ {_show(code, orig)} у оригинала")
    elif rule in ("gte", "lte"):
        o, c = _ordinal(a, orig), _ordinal(a, cand)
        tol = NUM_RTOL * max(abs(o), abs(c), 1e-12)
        ok = c >= o - tol if rule == "gte" else c <= o + tol
        sign = "≥" if rule == "gte" else "≤"
        msg = f"{name}: {_show(code, cand)}" + (f" {sign} {_show(code, orig)}" if ok
                                                 else f" — хуже оригинала ({_show(code, orig)})")
    elif rule == "superset":
        missing = _as_set(orig) - _as_set(cand)
        ok = not missing
        msg = f"{name}: {_show(code, cand)}" + ("" if ok else f" — нет {_show(code, tuple(sorted(missing)))}")
    else:
        raise ValueError(f"неизвестное правило {rule}")
    return Check(code, rule, critical, OK if ok else FAIL, orig, cand, msg)


def original_gaps(original: Item) -> list[str]:
    """Критичные ТТХ, которых нет у самого оригинала: по ним аналоги не проверялись."""
    cat = category(original.category)
    gaps = []
    for ca in cat.attributes:
        if not ca.critical or ca.compat == "ignore" or ca.absent_means is not None:
            continue
        if ca.applies_if is not None:
            cond = cat.attr(ca.applies_if[0])
            have = original.attrs.get(ca.applies_if[0], cond.absent_means if cond else None)
            if have != ca.applies_if[1]:
                continue
        if original.attrs.get(ca.attribute) is None:
            gaps.append(ca.attribute)
    return gaps


def check_compat(original: Item, candidate: Item) -> Verdict:
    """Проверка кандидата по правилам категории оригинала."""
    cat = category(original.category)
    if candidate.category != original.category:
        chk = Check("category", "equal", True, FAIL, original.category, candidate.category,
                    f"Категория: {candidate.category} ≠ {original.category}")
        return Verdict(candidate, INCOMPATIBLE, [chk])
    def eff(item: Item, code: str) -> Value | None:
        v = item.attrs.get(code)
        if v is None:
            rule = cat.attr(code)
            if rule is not None and rule.absent_means is not None:
                return rule.absent_means
        return v

    checks = []
    for ca in cat.attributes:
        if ca.compat == "ignore":
            continue
        if ca.applies_if is not None:
            cond_attr, cond_value = ca.applies_if
            if eff(original, cond_attr) != cond_value:
                continue
        orig, cand = eff(original, ca.attribute), eff(candidate, ca.attribute)
        if orig is None:
            # требование неизвестно — проверять нечего; об этом один раз сообщает original_gaps()
            continue
        checks.append(_check(ca.attribute, ca.compat, ca.critical, orig, cand))
    crit = [c for c in checks if c.critical]
    if any(c.status == FAIL for c in crit):
        status = INCOMPATIBLE
    elif any(c.status != OK for c in crit):
        status = NEEDS_CHECK
    else:
        status = COMPATIBLE
    return Verdict(candidate, status, checks)


# ------------------------------------------------------------------ предложения

def best_offer(item: Item, now: datetime | None = None, fresh_days: int = FRESH_DAYS) -> Offer | None:
    """Самое дешёвое свежее рублёвое предложение не «нет в наличии»."""
    now = now or datetime.now(timezone.utc)
    usable = [o for o in item.offers
              if o.currency == "RUB" and o.stock_status != "out_of_stock" and o.price > 0
              and (o.checked_at is None or now - o.checked_at <= timedelta(days=fresh_days))]
    return min(usable, key=lambda o: o.price) if usable else None


# ------------------------------------------------------------------ ранжирование

# Веса групп критериев по умолчанию. Технические критерии делят свою долю
# пропорционально default_weight категории.
DEFAULT_GROUP_WEIGHTS = {"price": 0.35, "tech": 0.30, "brand_tier": 0.15, "warranty": 0.10, "lead_time": 0.10}


@dataclass
class Ranking:
    verdicts: list[Verdict]
    criteria: list[Criterion]
    topsis: TopsisResult | None
    excluded_no_offer: list[Verdict]


def _criteria(category_code: str, group_weights: dict[str, float]) -> list[tuple[Criterion, str]]:
    """Список (критерий, источник значения). Источник: 'offer:price', 'attr:<code>', ..."""
    out: list[tuple[Criterion, str]] = [
        (Criterion("price", "cost", group_weights.get("price", 0)), "offer:price"),
        (Criterion("lead_time", "cost", group_weights.get("lead_time", 0)), "offer:lead_time"),
        (Criterion("warranty", "benefit", group_weights.get("warranty", 0)), "offer:warranty"),
        (Criterion("brand_tier", "benefit", group_weights.get("brand_tier", 0)), "item:brand_tier"),
    ]
    tech = [ca for ca in category(category_code).attributes if ca.criterion and ca.weight]
    tech_total = sum(ca.weight for ca in tech) or 1.0
    for ca in tech:
        w = group_weights.get("tech", 0) * ca.weight / tech_total
        out.append((Criterion(ca.attribute, ca.criterion, w), f"attr:{ca.attribute}"))
    return [(c, src) for c, src in out if c.weight > 0]


def _value(v: Verdict, src: str) -> float | None:
    kind, _, key = src.partition(":")
    if kind == "offer":
        o = v.offer
        if o is None:
            return None
        val = {"price": o.price, "lead_time": o.lead_time_days, "warranty": o.warranty_months}[key]
        return None if val is None else float(val)
    if kind == "item":
        t = brand_tier_ord(v.item.brand_tier)
        return None if t is None else float(t)
    raw = v.item.attrs.get(key)
    return None if raw is None else _ordinal(attribute(key), raw)


def _domain_worst(crit_src: list[tuple[Criterion, str]]) -> dict[str, float]:
    """Худшие значения, известные заранее: «нет» для логических признаков,
    минимальный ord для перечислений, noname для уровня производителя."""
    worst: dict[str, float] = {}
    for c, src in crit_src:
        kind, _, key = src.partition(":")
        if kind == "item":
            worst[c.code] = 0.0
        elif kind == "attr":
            a = attribute(key)
            if a.data_type == "boolean":
                worst[c.code] = 0.0 if c.kind == "benefit" else 1.0
            elif a.data_type == "enum":
                ords = [v.ord for v in a.values if v.ord is not None]
                if ords:
                    worst[c.code] = float(min(ords) if c.kind == "benefit" else max(ords))
    return worst


def rank(verdicts: Sequence[Verdict], category_code: str, group_weights: dict[str, float] | None = None,
         missing: str = "worst", now: datetime | None = None, fresh_days: int = FRESH_DAYS) -> Ranking:
    """TOPSIS по совместимым и требующим проверки кандидатам с доступным предложением.
    Несовместимые не ранжируются. Итоговый порядок: compatible, затем needs_check."""
    gw = group_weights or DEFAULT_GROUP_WEIGHTS
    pool = [v for v in verdicts if v.status != INCOMPATIBLE]
    for v in pool:
        v.offer = best_offer(v.item, now, fresh_days)
    with_offer = [v for v in pool if v.offer is not None]
    no_offer = [v for v in pool if v.offer is None]
    crit_src = _criteria(category_code, gw)
    criteria = [c for c, _ in crit_src]
    if not with_offer:
        return Ranking([], criteria, None, no_offer)

    matrix = [[_value(v, src) for _, src in crit_src] for v in with_offer]
    worst = _domain_worst(crit_src)
    res = topsis(matrix, criteria, missing, worst)
    data, keep_rows, used_crit, _, imputed = prepare(matrix, criteria, missing, worst)
    dom = pareto(data, [c.kind for c in used_crit])
    for k, i in enumerate(keep_rows):
        # «уступает» показываем только относительно совместимых вариантов
        with_offer[i].dominated_by = [with_offer[keep_rows[j]].item.id for j in dom[k]
                                      if with_offer[keep_rows[j]].status == COMPATIBLE]
    for i, v in enumerate(with_offer):
        v.closeness = res.closeness[i]
        v.imputed = [code for row, code in imputed if row == i]

    order = {COMPATIBLE: 0, NEEDS_CHECK: 1}
    ranked = sorted((v for v in with_offer if v.closeness is not None),
                    key=lambda v: (order[v.status], -(v.closeness or 0.0), v.item.id))
    for r, v in enumerate(ranked, start=1):
        v.rank = r
    return Ranking(ranked, criteria, res, no_offer)


def find_analogs(original: Item, candidates: Iterable[Item], group_weights: dict[str, float] | None = None,
                 missing: str = "worst", now: datetime | None = None, include_incompatible: bool = False,
                 fresh_days: int = FRESH_DAYS) -> tuple[Ranking, list[Verdict]]:
    """Полный цикл: проверка совместимости → ранжирование.
    Возвращает (ранжирование, несовместимые с причинами)."""
    verdicts = [check_compat(original, c) for c in candidates if c.id != original.id]
    incompatible = [v for v in verdicts if v.status == INCOMPATIBLE]
    ranking = rank(verdicts, original.category, group_weights, missing, now, fresh_days)
    return ranking, (incompatible if include_incompatible else [])
