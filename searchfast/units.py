"""Разбор величин с единицами измерения и перевод в базовую единицу."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from .dictionary import UNITS, Unit, attribute
from .text import parse_number

_NUMBER = r"(?<![\d.,])(\d+(?:[.,]\d+)?)"
_WORD_END = r"(?![A-Za-zА-Яа-яЁё0-9])"


@dataclass(frozen=True)
class Quantity:
    value: float          # в исходной единице
    unit: Unit
    start: int
    end: int
    raw: str

    @property
    def base_value(self) -> float:
        return to_base(self.value, self.unit)


def to_base(value: float, unit: Unit) -> float:
    return round(value * unit.to_base, 9)


def from_base(value: float, unit: Unit) -> float:
    return round(value / unit.to_base, 9)


@lru_cache(maxsize=None)
def _alias_table(dimension: str) -> list[tuple[str, Unit]]:
    pairs: list[tuple[str, Unit]] = []
    for u in UNITS:
        if u.dimension != dimension:
            continue
        for alias in {u.name_ru.lower(), u.code.lower(), *(a.lower() for a in u.aliases)}:
            pairs.append((alias, u))
    pairs.sort(key=lambda p: len(p[0]), reverse=True)   # самый длинный синоним первым
    return pairs


@lru_cache(maxsize=None)
def _quantity_re(dimension: str) -> re.Pattern[str]:
    aliases = "|".join(re.escape(a) for a, _ in _alias_table(dimension))
    return re.compile(_NUMBER + r"\s?(" + aliases + r")" + _WORD_END, re.IGNORECASE)


def unit_by_alias(alias: str, dimension: str) -> Unit | None:
    alias = alias.strip().lower()
    for a, u in _alias_table(dimension):
        if a == alias:
            return u
    return None


def find_quantities(text: str, dimension: str) -> list[Quantity]:
    """Все величины заданного измерения в тексте: «120 Вт», «1,25G», «20км»."""
    out = []
    for m in _quantity_re(dimension).finditer(text):
        u = unit_by_alias(m.group(2), dimension)
        if u is None:
            continue
        out.append(Quantity(parse_number(m.group(1)), u, m.start(), m.end(), m.group(0)))
    return out


def parse_quantity(text: str, dimension: str) -> Quantity | None:
    """Первая величина заданного измерения или None."""
    found = find_quantities(text, dimension)
    return found[0] if found else None


def format_value(attr_code: str, base_value: float) -> str:
    """Значение из базовой единицы → строка в единице отображения атрибута."""
    a = attribute(attr_code)
    if a.display_unit is None:
        return f"{base_value:g}"
    u = next(x for x in UNITS if x.code == a.display_unit)
    return f"{from_base(base_value, u):g} {u.name_ru}"
