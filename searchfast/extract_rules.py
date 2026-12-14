"""Экстрактор ТТХ на правилах (baseline для главы 3).

Каждое значение возвращается с цитатой-обоснованием (evidence) и позицией
в очищенном тексте. Значения, выведенные косвенно (например, длина волны
из обозначения стандарта 1000BASE-LX), получают пониженную уверенность.

Правило экстрактора: лучше не извлечь, чем извлечь неверно. Если текст
неоднозначен (два разных значения одного атрибута), атрибут пропускается.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable

from .dictionary import Attribute, attribute, category
from .text import clean_text, parse_number
from .units import find_quantities, to_base, unit_by_alias

Value = float | bool | str | tuple[str, ...]

CONF_EXPLICIT = 0.95   # значение прямо написано в тексте
CONF_PATTERN = 0.85    # значение из устойчивого шаблона записи
CONF_IMPLIED = 0.75    # выведено из обозначения стандарта / модели


@dataclass(frozen=True)
class Extraction:
    code: str
    value: Value              # числа — в базовой единице; enum — код или кортеж кодов
    value_raw: str
    evidence: str
    start: int
    end: int
    confidence: float
    unit_raw: str | None = None
    method: str = "rules"


class _Collector:
    """Собирает кандидатов и разрешает конфликты по атрибуту."""

    def __init__(self, text: str, allowed: set[str]):
        self.text = text
        self.allowed = allowed
        self.items: dict[str, list[Extraction]] = {}

    def add(self, code: str, value: Value, start: int, end: int, confidence: float,
            value_raw: str | None = None, unit_raw: str | None = None) -> None:
        if code not in self.allowed:
            return
        ev = self.text[start:end]
        self.items.setdefault(code, []).append(
            Extraction(code, value, value_raw or ev, ev, start, end, confidence, unit_raw))

    def has(self, code: str) -> bool:
        return code in self.items

    def value(self, code: str) -> Value | None:
        res = self._resolve(code)
        return res.value if res else None

    def _resolve(self, code: str) -> Extraction | None:
        cands = self.items.get(code)
        if not cands:
            return None
        a = attribute(code)
        if a.is_multi:
            codes: list[str] = []
            for c in sorted(cands, key=lambda e: e.start):
                vals = c.value if isinstance(c.value, tuple) else (c.value,)
                for v in vals:
                    if v not in codes:
                        codes.append(str(v))
            first = min(cands, key=lambda e: e.start)
            last = max(cands, key=lambda e: e.end)
            span = self.text[first.start:last.end] if len(cands) > 1 else first.evidence
            return Extraction(code, tuple(codes), span, span, first.start, last.end,
                              min(c.confidence for c in cands), first.unit_raw)
        best_conf = max(c.confidence for c in cands)
        top = [c for c in cands if c.confidence == best_conf]
        distinct = {_key(c.value) for c in top}
        if len(distinct) > 1:
            return None                       # неоднозначно — не извлекаем
        return min(top, key=lambda e: e.start)

    def result(self) -> list[Extraction]:
        out = []
        for code in self.items:
            r = self._resolve(code)
            if r is not None:
                out.append(r)
        return sorted(out, key=lambda e: e.start)


def _key(v: Value) -> Value:
    return round(v, 6) if isinstance(v, float) else v


# ---------------------------------------------------------------- перечисления

def _syn_regex(syn: str) -> str:
    return r"(?<![\w+])" + re.escape(syn) + r"(?![\w+])"


@lru_cache(maxsize=None)
def _enum_patterns(attr_code: str) -> list[tuple[re.Pattern[str], str]]:
    a = attribute(attr_code)
    pats = []
    for v in a.values:
        for syn in {v.code, v.label_ru, *v.synonyms}:
            pats.append((re.compile(_syn_regex(syn.lower()), re.IGNORECASE), v.code))
    return pats


def _enum_matches(text: str, attr_code: str) -> list[tuple[int, int, str]]:
    found = []
    for pat, code in _enum_patterns(attr_code):
        for m in pat.finditer(text):
            found.append((m.start(), m.end(), code))
    # убираем совпадения, вложенные в более длинные («управляемый» внутри «web-управляемый»)
    found.sort(key=lambda t: (t[0], -(t[1] - t[0])))
    kept: list[tuple[int, int, str]] = []
    for s, e, c in found:
        if any(ks <= s and e <= ke and (ks, ke) != (s, e) for ks, ke, _ in kept):
            continue
        kept.append((s, e, c))
    return kept


def _extract_enum(col: _Collector, attr_code: str) -> None:
    for s, e, code in _enum_matches(col.text, attr_code):
        col.add(attr_code, code if not attribute(attr_code).is_multi else (code,), s, e, CONF_EXPLICIT)


# ---------------------------------------------------------------- общие числа

def _add_quantity(col: _Collector, code: str, m: re.Match[str], num_group: int, unit_group: int,
                  confidence: float = CONF_EXPLICIT) -> None:
    a = attribute(code)
    u = unit_by_alias(m.group(unit_group), a.dimension or "")
    if u is None:
        return
    raw_num = m.group(num_group)
    col.add(code, to_base(parse_number(raw_num), u), m.start(), m.end(), confidence,
            value_raw=f"{raw_num} {m.group(unit_group)}", unit_raw=m.group(unit_group))


def _add_int(col: _Collector, code: str, m: re.Match[str], group: int,
             confidence: float = CONF_EXPLICIT) -> None:
    col.add(code, float(int(m.group(group))), m.start(), m.end(), confidence, value_raw=m.group(group))


_X = r"\s*[xх]\s*"     # «8x», «8 х» — латинская и кириллическая буква


# ---------------------------------------------------------------- SFP-модули

# Обозначения IEEE 802.3: среда передачи → (тип волокна, длина волны, разъём)
_ETH_STD = {
    "SX": ("mm", 850, None), "SR": ("mm", 850, None), "LRM": ("mm", 1310, None),
    "FX": ("mm", 1310, None), "LX": ("sm", 1310, None), "LX10": ("sm", 1310, None),
    "LR": ("sm", 1310, None), "EX": ("sm", 1310, None), "ER": ("sm", 1550, None),
    "ZX": ("sm", 1550, None), "ZR": ("sm", 1550, None), "BX": ("sm", None, None),
    "BX10": ("sm", None, None), "T": ("copper", None, "rj45"),
}
_ETH_STD_RE = re.compile(r"(?<![\w])(\d+(?:\.\d+)?)(G?)BASE-?(LRM|LX10|BX10|[A-Z]{1,2})(?![\w])", re.IGNORECASE)

# Линейные скорости → номинальная скорость Ethernet, Мбит/с
_LINE_RATES = {1.25: 1000, 2.5: 2500, 10.3: 10000, 10.31: 10000, 10.3125: 10000, 25.78: 25000, 25.78125: 25000}
_KNOWN_WAVELENGTHS = {850, 1270, 1310, 1330, 1490, 1550} | set(range(1470, 1612, 20))
MM_MAX_REACH_M = 2000


def _sfp(col: _Collector) -> None:
    t = col.text
    for a in ("sfp_form", "fiber_mode", "connector"):
        _extract_enum(col, a)

    # стандарт Ethernet: 1000BASE-LX, 10GBASE-SR
    for m in _ETH_STD_RE.finditer(t):
        speed = parse_number(m.group(1)) * (1000 if m.group(2) else 1)
        medium = m.group(3).upper()
        col.add("data_rate", float(speed), m.start(), m.end(), CONF_PATTERN)
        if medium in _ETH_STD:
            mode, wl, conn = _ETH_STD[medium]
            col.add("fiber_mode", mode, m.start(), m.end(), CONF_IMPLIED)
            if wl:
                col.add("wavelength_tx", float(wl), m.start(), m.end(), CONF_IMPLIED)
            if conn:
                col.add("connector", conn, m.start(), m.end(), CONF_IMPLIED)
            if medium.startswith("BX"):
                col.add("bidi", True, m.start(), m.end(), CONF_PATTERN)

    # скорость: «1.25G», «10Gb/s», «1,25 Гбит/с»
    for q in find_quantities(t, "bitrate"):
        v = q.value if q.unit.code == "gbps" else None
        if v is None:
            continue
        nominal = _LINE_RATES.get(round(v, 5), v * 1000)
        col.add("data_rate", float(nominal), q.start, q.end, CONF_EXPLICIT, value_raw=q.raw, unit_raw=q.unit.code)

    # длины волн: «Tx1310/Rx1550», «1310/1550нм», «1310нм»
    pair = re.search(r"tx\s*:?\s*(\d{3,4})\s*(?:nm|нм)?\s*/?\s*,?\s*rx\s*:?\s*(\d{3,4})\s*(?:nm|нм)?", t, re.IGNORECASE)
    if not pair:
        pair = re.search(r"(?<!\d)(\d{4})\s*/\s*(\d{4})\s*(?:nm|нм)(?![\w])", t, re.IGNORECASE)
    if pair:
        col.add("wavelength_tx", float(pair.group(1)), pair.start(), pair.end(), CONF_EXPLICIT)
        col.add("wavelength_rx", float(pair.group(2)), pair.start(), pair.end(), CONF_EXPLICIT)
        col.add("bidi", True, pair.start(), pair.end(), CONF_PATTERN)
    else:
        qs = find_quantities(t, "wavelength")
        for q in qs:
            col.add("wavelength_tx", q.base_value, q.start, q.end, CONF_EXPLICIT, value_raw=q.raw)
        if not qs and not col.has("wavelength_tx"):
            for m in re.finditer(r"(?<![\w.,/-])(\d{3,4})(?![\w.,/-])", t):
                if int(m.group(1)) in _KNOWN_WAVELENGTHS:
                    col.add("wavelength_tx", float(m.group(1)), m.start(), m.end(), 0.6)

    # BiDi / WDM
    for m in re.finditer(r"(?<![\w])(bidi|bi-di|wdm|одно волокно|single fiber|simplex)(?![\w])", t, re.IGNORECASE):
        col.add("bidi", True, m.start(), m.end(), CONF_EXPLICIT)

    # дальность: «20км», «300m», «до 80 км» — берём наибольшую
    lengths = [q for q in find_quantities(t, "length") if q.unit.code in ("m", "km")]
    if lengths:
        q = max(lengths, key=lambda x: x.base_value)
        col.add("reach", q.base_value, q.start, q.end, CONF_EXPLICIT, value_raw=q.raw, unit_raw=q.unit.code)

    # физика: многомодовое волокно не передаёт дальше ~2 км (1000BASE-LX по MMF — 550 м,
    # 100BASE-FX — 2 км), значит модуль с большей дальностью — одномодовый
    reach = col.value("reach")
    if (not col.has("fiber_mode") and isinstance(reach, float) and reach > MM_MAX_REACH_M
            and col.value("connector") != "rj45"):
        src = next(e for e in col.items["reach"] if _key(e.value) == _key(reach))
        col.add("fiber_mode", "sm", src.start, src.end, CONF_IMPLIED)

    # DDM/DOM
    m = re.search(r"(без|no|w/o|without)\s+(ddm|dom|ddmi)(?![\w])", t, re.IGNORECASE)
    if m:
        col.add("ddm", False, m.start(), m.end(), CONF_EXPLICIT)
    else:
        m = re.search(r"(?<![\w])(ddm|dom|ddmi)(?![\w])", t, re.IGNORECASE)
        if m:
            col.add("ddm", True, m.start(), m.end(), CONF_EXPLICIT)

    # температурный диапазон
    m = re.search(r"-\s?40\s*(?:°\s?c|°)?\s*(?:\.\.\.?|…|~|до|to|-)\s*\+?\s?(?:85|70)", t, re.IGNORECASE)
    if m:
        col.add("temp_range", "industrial", m.start(), m.end(), CONF_EXPLICIT)
    else:
        m = re.search(r"(?<![-\d.,])0\s*(?:°\s?c|°)?\s*(?:\.\.\.?|…|~|до|to)\s*\+?\s?70", t, re.IGNORECASE)
        if m:
            col.add("temp_range", "commercial", m.start(), m.end(), CONF_EXPLICIT)
    _extract_enum(col, "temp_range")

    # прошивка: «совместим с Cisco», «для Huawei», «универсальный (MSA)»
    vendors = "|".join(re.escape(s) for v in attribute("vendor_coding").values
                       if v.code != "generic" for s in (v.code, *v.synonyms))
    for m in re.finditer(r"(совместим\w*|compatible|прошив\w*|кодиров\w*|для|под|аналог)\s+(?:с\s+|со\s+|with\s+|под\s+|для\s+)?("
                         + vendors + r")(?![\w])", t, re.IGNORECASE):
        code = _enum_code(attribute("vendor_coding"), m.group(2))
        if code:
            col.add("vendor_coding", code, m.start(), m.end(), CONF_EXPLICIT)
    for m in re.finditer(r"(?<![\w])(универсальн\w*|generic|msa)(?![\w])", t, re.IGNORECASE):
        col.add("vendor_coding", "generic", m.start(), m.end(), CONF_PATTERN)

    # согласование: 10G в корпусе SFP — это SFP+ («SFP-10G-LR»), 25G — SFP28
    rate = col.value("data_rate")
    form = col.value("sfp_form")
    if form == "sfp" and isinstance(rate, float) and rate in (10000.0, 25000.0):
        col.items.pop("sfp_form")
        src = next(e for e in col.items["data_rate"] if _key(e.value) == _key(rate))
        col.add("sfp_form", "sfp+" if rate == 10000.0 else "sfp28", src.start, src.end, CONF_IMPLIED)


def _enum_code(a: Attribute, raw: str) -> str | None:
    raw = raw.strip().lower()
    for v in a.values:
        if raw == v.code.lower() or raw == v.label_ru.lower() or raw in (s.lower() for s in v.synonyms):
            return v.code
    return None


# ---------------------------------------------------------------- коммутаторы

_SPEED_TOKEN = r"(10/100/1000|10/100|2\.5g|10g|1000|100|ge|fe|gigabit|гигабит\w*)"
_ETH_NAME_RE = re.compile(r"(?<![\w])(fast\s+ethernet|gigabit\s+ethernet|10/100/1000\s?(?:m|мбит/с|mbps)|10/100\s?(?:m|мбит/с|mbps))"
                          r"(?![\w])", re.IGNORECASE)
_SPEED_MAP = {"10/100/1000": 1000, "10/100": 100, "1000": 1000, "100": 100, "ge": 1000,
              "fe": 100, "gigabit": 1000, "2.5g": 2500, "10g": 10000}


def _speed(token: str) -> float:
    token = token.lower()
    if token.startswith("гигабит"):
        return 1000.0
    return float(_SPEED_MAP[token])


def _switch(col: _Collector) -> None:
    t = col.text
    for a in ("poe_standard", "form_factor_net"):
        _extract_enum(col, a)

    # управление: L3 > smart > L2 > неуправляемый, если упомянуто несколько
    managed = {c for _, _, c in _enum_matches(t, "managed")}
    for pref in ("l3", "smart", "l2", "unmanaged"):
        if pref in managed:
            s, e, _ = next(x for x in _enum_matches(t, "managed") if x[2] == pref)
            col.add("managed", pref, s, e, CONF_EXPLICIT)
            break

    # группы медных портов: «8x10/100/1000», «24xGE», «8 портов 10/100 Мбит/с»
    groups: list[tuple[int, float, int, int]] = []
    for m in re.finditer(r"(?<!\d)(\d{1,2})" + _X + r"(?:rj-?45\s*)?" + _SPEED_TOKEN + r"(?:\s*(?:base-?t|мбит/с|mbps|m))?(?![\w+])",
                         t, re.IGNORECASE):
        groups.append((int(m.group(1)), _speed(m.group(2)), m.start(), m.end()))
    for m in re.finditer(r"(?<!\d)(\d{1,2})\s*(?:медн\w*\s+)?порт(?:а|ов)?\s+(?:rj-?45\s+)?(?:ethernet\s+)?" + _SPEED_TOKEN
                         + r"(?:\s*(?:мбит/с|mbps|base-?t))?(?![\w+])", t, re.IGNORECASE):
        groups.append((int(m.group(1)), _speed(m.group(2)), m.start(), m.end()))
    uplink_groups = []
    for m in re.finditer(r"(?<!\d)(\d{1,2})\s*(?:[xх]\s*)?(?:порт\w*\s+)?uplink\w*\s*(?:порт\w*\s*)?(?:" + _SPEED_TOKEN
                         + r"|(\d+(?:[.,]\d+)?)\s?(гбит/с|мбит/с|g|m))(?![\w+])(?!\s*sfp)", t, re.IGNORECASE):
        if m.group(2):
            speed = _speed(m.group(2))
        else:
            u = unit_by_alias(m.group(4), "bitrate")
            if u is None:
                continue
            speed = to_base(parse_number(m.group(3)), u)
        uplink_groups.append((int(m.group(1)), speed, m.start(), m.end()))
    # одна и та же группа портов часто описана дважды (в названии и в описании)
    unique: dict[tuple[int, float], tuple[int, float, int, int]] = {}
    for g in groups:
        unique.setdefault((g[0], g[1]), g)
    groups = list(unique.values())
    if groups:
        access = max(groups, key=lambda g: g[0])
        groups += uplink_groups
        total = sum(g[0] for g in groups)
        s, e = min(g[2] for g in groups), max(g[3] for g in groups)
        col.add("ports_rj45", float(total), s, e, CONF_PATTERN, value_raw=str(total))
        col.add("port_speed_max", access[1], access[2], access[3], CONF_PATTERN)
        others = [g for g in groups if g is not access]
        if others:
            up = max(others, key=lambda g: g[1])
            col.add("uplink_speed", up[1], up[2], up[3], CONF_PATTERN)
    else:
        m = re.search(r"количество\s+портов(?:\s*\(общее\))?\s*[:\-]?\s*(\d{1,2})(?!\d)", t, re.IGNORECASE)
        if m:
            # «общее» включает и SFP; если SFP не упомянуты — это медные порты
            if not re.search(r"sfp", t, re.IGNORECASE):
                _add_int(col, "ports_rj45", m, 1, CONF_EXPLICIT)
        else:
            m = re.search(r"(?<!\d)(\d{1,2})\s*-?\s*(?:ми\s*|ти\s*|и\s*)?(?:медн\w*\s+|гигабитн\w*\s+)?(?:порт(?:а|ов|овый|овым|ами)?|port|ports)(?![\w])(?!\s*(?:poe|пое|sfp))",
                          t, re.IGNORECASE)
            if m:
                _add_int(col, "ports_rj45", m, 1, CONF_PATTERN)
        m = _ETH_NAME_RE.search(t)
        if m:
            sp = 100.0 if ("fast" in m.group(1).lower() or not m.group(1).startswith("10/100/1000")
                           and "gigabit" not in m.group(1).lower()) else 1000.0
            col.add("port_speed_max", sp, m.start(), m.end(), CONF_EXPLICIT)
        else:
            m = re.search(r"(?<![\w])(гигабитн\w*|gigabit|\d{1,2}g(?=\s|$)|10/100/1000)(?![\w/])", t, re.IGNORECASE)
            if m:
                col.add("port_speed_max", 1000.0, m.start(), m.end(), CONF_PATTERN)
            else:
                m = re.search(r"(?<![\w])(10/100)(?![\w/])", t)
                if m:
                    col.add("port_speed_max", 100.0, m.start(), m.end(), CONF_PATTERN)

    # uplink: «2 uplink 1 Гбит/с», «uplink GE»
    m = re.search(r"uplink\w*\s*(?:порт\w*\s*)?(?:" + _SPEED_TOKEN + r"|(\d+(?:[.,]\d+)?)\s?(гбит/с|мбит/с|g|m))(?![\w+])",
                  t, re.IGNORECASE)
    if m:
        if m.group(1):
            col.add("uplink_speed", _speed(m.group(1)), m.start(), m.end(), CONF_EXPLICIT)
        else:
            u = unit_by_alias(m.group(3), "bitrate")
            if u:
                col.add("uplink_speed", to_base(parse_number(m.group(2)), u), m.start(), m.end(), CONF_EXPLICIT)

    # SFP-слоты: «4xSFP+», «2 порта SFP», «2 SFP»
    for m in re.finditer(r"(?<![\d.])(\d{1,2})\s*(?:[xх*]\s*)?(?:порт\w*\s+)?(?:(?:\d+/)*\d+base-?(?:x|fx|lx|sx)\s*\(?)?"
                         r"(?:combo\s+)?(?:gigabit\s+)?(?:minigbic\s*\(?)?(?:10g\s+)?sfp\+?(?![\w])",
                         t, re.IGNORECASE):
        _add_int(col, "ports_sfp", m, 1)
    for m in re.finditer(r"(?<![\w])sfp\+?\s*[xх*]\s*(\d{1,2})(?!\d)", t, re.IGNORECASE):
        _add_int(col, "ports_sfp", m, 1)

    # PoE-порты: «4 порта PoE+», «8xPoE», «PoE на 8 портах»
    for m in re.finditer(r"(?<!\d)(\d{1,2})\s*(?:[xх]\s*)?(?:порт\w*\s+)?(?:с\s+)?(?:poe|пое)\+*(?![\w])", t, re.IGNORECASE):
        _add_int(col, "poe_ports", m, 1)
    for m in re.finditer(r"(?:poe|пое)\+*\s+(?:на\s+)?(\d{1,2})\s*порт", t, re.IGNORECASE):
        _add_int(col, "poe_ports", m, 1)
    for m in re.finditer(r"до\s+(\d{1,2})\s+порт\w*\s+(?:poe|пое)", t, re.IGNORECASE):
        _add_int(col, "poe_ports", m, 1)

    # PoE — ключевое свойство, его всегда указывают; нет ни одного упоминания → PoE-портов нет.
    # Цитата — начало описания (то, в чём упоминания нет); уверенность понижена.
    if not col.has("poe_ports") and not re.search(r"(?<![\w])(poe|пое)|802\.3(af|at|bt)|питани\w* по (ethernet|кабел)",
                                                   t, re.IGNORECASE):
        end = min(len(t), 120)
        col.add("poe_ports", 0.0, 0, end, CONF_IMPLIED, value_raw="нет упоминания PoE")

    # стандарт «802.3af/at» → оба
    for m in re.finditer(r"802\.3(af|at|bt)((?:\s*/\s*(?:af|at|bt))+)", t, re.IGNORECASE):
        codes = tuple(f"802.3{x.lower()}" for x in re.findall(r"af|at|bt", m.group(0), re.IGNORECASE))
        col.add("poe_standard", codes, m.start(), m.end(), CONF_EXPLICIT)

    # бюджет PoE: «бюджет PoE 120 Вт», «PoE 65W», «мощность PoE до 250 Вт»
    budget_re = (r"(?:бюджет\w*\s*(?:poe\+*\s*)?|(?:poe\s+)?power\s+budget\s*|мощност\w*\s+poe\+*\s*|(?<![\w])poe\+*\s+(?:бюджет\w*\s*|budget\s*)?)"
                 r"[:\-]?\s*(?:до\s*|up\s+to\s*)?(\d+(?:[.,]\d+)?)\s?(вт|w)(?![\w])(?!\s*(?:на|per)\s+порт)")
    for m in re.finditer(budget_re, t, re.IGNORECASE):
        _add_quantity(col, "poe_budget", m, 1, 2)
    if not col.has("poe_budget"):
        for m in re.finditer(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s?(вт|w)\s+(?:poe|пое)(?![\w])", t, re.IGNORECASE):
            _add_quantity(col, "poe_budget", m, 1, 2, CONF_PATTERN)
    if not col.has("poe_budget") and re.search(r"(?<![\w])(poe|пое)", t, re.IGNORECASE):
        # PoE упомянут, а мощность записана отдельно («PoE 802.3af/at 370W»): берём,
        # только если в тексте ровно одна мощность и она не «потребление» и не «на порт»
        powers = [m for m in re.finditer(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s?(вт|w)(?![\w])", t, re.IGNORECASE)
                  if not re.search(r"потреб|consumption", t[max(0, m.start() - 30):m.start()], re.IGNORECASE)
                  and not re.match(r"\s*(?:на|per)\s+порт", t[m.end():], re.IGNORECASE)]
        if len(powers) == 1:
            _add_quantity(col, "poe_budget", powers[0], 1, 2, 0.7)

    # MTBF
    m = re.search(r"mtbf[^0-9]{0,25}(\d[\d ]*\d|\d)\s?(ч|h|час\w*)(?![\w])", t, re.IGNORECASE)
    if m:
        col.add("mtbf", float(m.group(1).replace(" ", "")), m.start(), m.end(), CONF_EXPLICIT)

    _power_consumption(col)


def _power_consumption(col: _Collector) -> None:
    m = re.search(r"(?:потребля\w*\s+мощност\w*|энергопотреблени\w*|потреблени\w*|power\s+consumption)"
                  r"[^0-9]{0,20}(?:до\s*|<\s*|max\.?\s*)?(\d+(?:[.,]\d+)?)\s?(вт|w)(?![\w])", col.text, re.IGNORECASE)
    if m:
        _add_quantity(col, "power_consumption", m, 1, 2)


# ---------------------------------------------------------------- видеонаблюдение

def _camera(col: _Collector) -> None:
    t = col.text
    for a in ("camera_form", "video_codec", "ip_rating", "poe_standard"):
        _extract_enum(col, a)
    for q in find_quantities(t, "resolution"):
        col.add("resolution_mp", q.base_value, q.start, q.end, CONF_EXPLICIT, value_raw=q.raw)
    if not col.has("resolution_mp"):
        m = re.search(r"(?<!\d)(1080p|full\s?hd)(?![\w])", t, re.IGNORECASE)
        if m:
            col.add("resolution_mp", 2.0, m.start(), m.end(), CONF_IMPLIED)
    # фокус: «2.8 мм», «2.8-12 мм» → минимальное
    m = re.search(r"(?<![\d.,])(\d+(?:[.,]\d+)?)\s*(?:-\s*\d+(?:[.,]\d+)?\s*)?(мм|mm)(?![\w])", t, re.IGNORECASE)
    if m:
        _add_quantity(col, "focal_length", m, 1, 2)
    m = re.search(r"(?<![\w])(?:ик|ir|подсветк\w*|exir)(?![а-яё])[^0-9]{0,25}(?:до\s*|up\s+to\s*)?(\d+)\s?(м|m)(?![\w])", t, re.IGNORECASE)
    if m:
        _add_quantity(col, "ir_range", m, 1, 2)
    m = re.search(r"(?<![\w])onvif(?![\w])", t, re.IGNORECASE)
    if m:
        col.add("onvif", True, m.start(), m.end(), CONF_EXPLICIT)
    m = re.search(r"(?<![\d.,])(\d{1,2})\s?(в|v)\s*(?:dc|пост\w*)(?![\w])|(?:dc|питани\w*)\s*(\d{1,2})\s?(в|v)(?![\w])", t, re.IGNORECASE)
    if m:
        if m.group(1):
            _add_quantity(col, "supply_voltage", m, 1, 2)
        else:
            _add_quantity(col, "supply_voltage", m, 3, 4)
    _power_consumption(col)


# Схема именования Dahua: NVR<серия><число HDD><каналы, 2 цифры>[-<N>P — PoE-порты].
# Это знание о производителе, а не текст описания → уверенность CONF_IMPLIED.
_DAHUA_NVR_RE = re.compile(r"(?<![A-Z0-9])(?:DHI-|DH-)?NVR(\d)(\d)(\d{2})[A-Z]*(?:-(\d{1,2})P)?", re.IGNORECASE)


def _nvr(col: _Collector) -> None:
    t = col.text
    _extract_enum(col, "video_codec")
    m = _DAHUA_NVR_RE.search(t)
    if m and re.search(r"dahua|dhi-|dh-", t, re.IGNORECASE):
        col.add("hdd_bays", float(int(m.group(2))), m.start(), m.end(), CONF_IMPLIED)
        col.add("channels", float(int(m.group(3))), m.start(), m.end(), CONF_IMPLIED)
        if m.group(4):
            col.add("poe_ports", float(int(m.group(4))), m.start(), m.end(), CONF_IMPLIED)
    m = re.search(r"(?<!\d)(\d{1,3})\s*-?\s*(?:х\s*)?(?:канальн\w*|канал\w*|ch|channel\w*)(?![\w])", t, re.IGNORECASE)
    if m:
        _add_int(col, "channels", m, 1)
    m = re.search(r"(?:входящ\w*|incoming)[^0-9]{0,25}(?:до\s*)?(\d+(?:[.,]\d+)?)\s?(мбит/с|mbps|mbit/s)", t, re.IGNORECASE)
    if m:
        _add_quantity(col, "incoming_bitrate", m, 1, 2)
    m = re.search(r"(?<!\d)(\d)\s*(?:[xх]\s*)?(?:sata|hdd|жестк\w*\s+диск\w*|отсек\w*|слот\w*\s+(?:для\s+)?(?:hdd|жестк))", t, re.IGNORECASE)
    if m:
        _add_int(col, "hdd_bays", m, 1)
    m = re.search(r"(?:до|up\s+to)\s*(\d+(?:[.,]\d+)?)\s?(тб|tb)(?![\w])", t, re.IGNORECASE)
    if m:
        _add_quantity(col, "hdd_max_capacity", m, 1, 2)
    for m in re.finditer(r"(?<!\d)(\d{1,2})\s*(?:[xх]\s*)?(?:порт\w*\s+)?(?:poe|пое)\+*(?![\w])", t, re.IGNORECASE):
        _add_int(col, "poe_ports", m, 1)
    m = re.search(r"(?<![\w])onvif(?![\w])", t, re.IGNORECASE)
    if m:
        col.add("onvif", True, m.start(), m.end(), CONF_EXPLICIT)


# ---------------------------------------------------------------- накопители и кабель

# Коды серий в артикулах производителей HDD (знание о производителе → CONF_IMPLIED):
#   Seagate ST<ёмкость><серия>: VX/VE — SkyHawk (видеонаблюдение), VM — Video/Pipeline (видеозапись),
#                               DM — BarraCuda (ПК, 3.5"), LM — BarraCuda Mobile (2.5"), VN — IronWolf (NAS)
#   WD <ёмкость><серия>: PURZ/PURX/PURP — Purple (видеонаблюдение), EZEX/EZAZ/EZAX/EZZX/EARZ/EARX — Blue (ПК)
_SEAGATE_RE = re.compile(r"(?<![A-Z0-9])ST\d{3,5}(VX|VE|VM|DM|LM|VN)\d{3}", re.IGNORECASE)
# WD: PUR* — Purple (видеонаблюдение); EZ*/EAR* — Blue, FZ* — Black (ПК)
_WD_RE = re.compile(r"(?<![A-Z0-9])WD\d{2,3}(PUR[XZP]|EZEX|EZAZ|EZAX|EZZX|EARZ|EARX|FZWX|FZBX|FZEX)", re.IGNORECASE)
_SEAGATE_SERIES = {"VX": (True, "3.5"), "VE": (True, "3.5"), "VM": (True, "3.5"), "DM": (False, "3.5"),
                   "LM": (False, "2.5"), "VN": (None, "3.5")}


# «без»/«нет» не включены: «работает без перерывов в системах видеонаблюдения» — не отрицание назначения
_NEGATION_RE = re.compile(r"(?<![\w])(не|not)(?![\w])", re.IGNORECASE)


def _hdd_model_codes(col: _Collector) -> None:
    t = col.text
    m = _SEAGATE_RE.search(t)
    if m:
        surv, form = _SEAGATE_SERIES[m.group(1).upper()]
        if surv is not None:
            col.add("surveillance_class", surv, m.start(), m.end(), CONF_IMPLIED)
        col.add("disk_form", form, m.start(), m.end(), CONF_IMPLIED)
    m = _WD_RE.search(t)
    if m:
        col.add("surveillance_class", m.group(1).upper().startswith("PUR"), m.start(), m.end(), CONF_IMPLIED)
        col.add("disk_form", "3.5", m.start(), m.end(), CONF_IMPLIED)
    m = re.search(r"(?<![\w])(barracuda|wd\s+blue|wd\s+black|ironwolf)(?![\w])", t, re.IGNORECASE)
    if m and not col.has("surveillance_class"):
        col.add("surveillance_class", False, m.start(), m.end(), CONF_PATTERN)


def _hdd(col: _Collector) -> None:
    t = col.text
    for a in ("disk_interface", "disk_form"):
        _extract_enum(col, a)
    caps = [q for q in find_quantities(t, "capacity") if q.base_value >= 100]
    if caps:
        q = caps[0]
        col.add("capacity", q.base_value, q.start, q.end, CONF_EXPLICIT, value_raw=q.raw)
    for q in find_quantities(t, "rotation"):
        col.add("rpm", q.base_value, q.start, q.end, CONF_EXPLICIT, value_raw=q.raw)
    for m in re.finditer(r"(?<![\w])(видеонаблюд\w*|surveillance|skyhawk|purple|pipeline)(?![\w])", t, re.IGNORECASE):
        # отрицание в том же предложении: «не позиционируется как накопитель для … видеонаблюдения»
        start = max(t.rfind(".", 0, m.start()), t.rfind(";", 0, m.start())) + 1
        negated = _NEGATION_RE.search(t, start, m.start())
        if negated:
            col.add("surveillance_class", False, negated.start(), m.end(), CONF_EXPLICIT)
        else:
            col.add("surveillance_class", True, m.start(), m.end(), CONF_EXPLICIT)
    _hdd_model_codes(col)


def _cable(col: _Collector) -> None:
    t = col.text
    for a in ("cable_cat", "conductor", "shielding"):
        _extract_enum(col, a)
    lengths = [q for q in find_quantities(t, "length") if q.unit.code == "m"]
    if lengths:
        q = lengths[0]
        col.add("pack_length", q.base_value, q.start, q.end, CONF_EXPLICIT, value_raw=q.raw)


# ---------------------------------------------------------------- расширение: товары монтажника

# Маркировка скорости Wi-Fi: AX3000, AC1200, N300, BE9300 — суммарная канальная скорость, Мбит/с;
# буквы задают поколение (n — Wi-Fi 4, ac — 5, ax — 6, be — 7).
_WIFI_CLASS_RE = re.compile(r"(?<![\w])(n|ac|ax|be)\s?(\d{3,5})(?![\w])", re.IGNORECASE)
_WIFI_GEN = {"n": "wifi4", "ac": "wifi5", "ax": "wifi6", "be": "wifi7"}


def _ports_speed(col: _Collector) -> None:
    """Порты RJ-45 и их скорость в общих формулировках: «4 порта LAN 10/100/1000», «гигабитные порты»."""
    t = col.text
    m = re.search(r"(?<!\d)(\d{1,2})\s*(?:[xх]\s*)?(?:lan|wan/lan|порт\w*|rj-?45|ethernet)", t, re.IGNORECASE)
    if m:
        _add_int(col, "ports_rj45", m, 1, CONF_PATTERN)
    m = _ETH_NAME_RE.search(t) or re.search(r"(?<![\w])(10/100/1000|1000\s?мбит/с|гигабит\w*|gigabit|2\.5g)(?![\w])", t, re.IGNORECASE)
    if m:
        token = m.group(1).lower()
        speed = 2500.0 if "2.5" in token else 1000.0 if ("1000" in token or "гигабит" in token or "gigabit" in token) else 100.0
        col.add("port_speed_max", speed, m.start(), m.end(), CONF_PATTERN)
    elif (m := re.search(r"(?<![\w])(10/100|fast\s+ethernet|100\s?мбит/с)(?![\w])", t, re.IGNORECASE)):
        col.add("port_speed_max", 100.0, m.start(), m.end(), CONF_PATTERN)


def _wifi(col: _Collector) -> None:
    t = col.text
    for a in ("wifi_standard", "wifi_bands", "ip_rating"):
        _extract_enum(col, a)
    # тип устройства — по первому упоминанию: в названии «Wi-Fi роутер», а в описании
    # могут встречаться «режим точки доступа», «mesh», «ретранслятор» как возможности роутера
    roles = _enum_matches(t, "wifi_role")
    if roles:
        s0, e0, code = min(roles, key=lambda x: x[0])
        col.add("wifi_role", code, s0, e0, CONF_EXPLICIT)
    for m in _WIFI_CLASS_RE.finditer(t):
        col.add("wifi_standard", _WIFI_GEN[m.group(1).lower()], m.start(), m.end(), CONF_IMPLIED)
        col.add("wifi_speed", float(int(m.group(2))), m.start(), m.end(), CONF_PATTERN, value_raw=m.group(0))
    if not col.has("wifi_bands"):
        m = re.search(r"двухдиапазонн\w*|dual[- ]band", t, re.IGNORECASE)
        if m:
            col.add("wifi_bands", ("band24", "band5"), m.start(), m.end(), CONF_PATTERN)
    m = re.search(r"(?<![\w])(4g|lte|3g/4g)(?![\w])|sim[- ]?карт\w*|сим[- ]?карт\w*|слот\w* (?:для )?(?:sim|сим)", t, re.IGNORECASE)
    if m:
        col.add("lte_modem", True, m.start(), m.end(), CONF_EXPLICIT)
    m = re.search(r"питани\w*\s+(?:по\s+)?(?:passive\s+)?poe|poe[- ]?питани\w*|(?:802\.3af|802\.3at)\s*(?:pd|питани)", t, re.IGNORECASE)
    if m:
        col.add("poe_powered", True, m.start(), m.end(), CONF_EXPLICIT)
    _ports_speed(col)


def _analog_formats(col: _Collector) -> None:
    _extract_enum(col, "analog_format")
    m = re.search(r"(?<![\w])4\s?(?:в|in|-in-)\s?1(?![\w])", col.text, re.IGNORECASE)
    if m:          # «4 в 1» — AHD/TVI/CVI/CVBS переключаемые
        col.add("analog_format", ("ahd", "tvi", "cvi", "cvbs"), m.start(), m.end(), CONF_PATTERN)


def _analog_camera(col: _Collector) -> None:
    _camera(col)             # разрешение, фокус, ИК, корпус, IP — те же формулировки, что у IP-камер
    _analog_formats(col)


def _dvr(col: _Collector) -> None:
    _nvr(col)                # каналы, отсеки HDD, кодеки
    _analog_formats(col)
    for q in find_quantities(col.text, "resolution"):
        col.add("resolution_mp", q.base_value, q.start, q.end, CONF_EXPLICIT, value_raw=q.raw)
    if not col.has("resolution_mp"):
        m = re.search(r"(?<![\w])(1080p|1080n|720p|5m-n|4k)(?![\w])", col.text, re.IGNORECASE)
        if m:
            mp = {"1080p": 2.0, "1080n": 1.0, "720p": 1.0, "5m-n": 2.5, "4k": 8.0}[m.group(1).lower()]
            col.add("resolution_mp", mp, m.start(), m.end(), CONF_IMPLIED)


def _poe_device(col: _Collector) -> None:
    t = col.text
    for a in ("poe_device", "poe_standard"):
        _extract_enum(col, a)
    m = re.search(r"(?<!\d)(\d{1,3}(?:[.,]\d)?)\s?(вт|w)(?![\w])", t, re.IGNORECASE)
    if m:
        _add_quantity(col, "poe_out_power", m, 1, 2, CONF_PATTERN)
    if not col.has("poe_out_power") and col.has("poe_standard"):
        std = col.value("poe_standard")
        best = max(std, key=lambda c: {"passive": 0, "802.3af": 1, "802.3at": 2, "802.3bt": 3}.get(c, 0)) if isinstance(std, tuple) else std
        watts = {"802.3af": 15.4, "802.3at": 30.0, "802.3bt": 60.0}.get(best)
        if watts:
            ev = col.items["poe_standard"][0]
            col.add("poe_out_power", watts, ev.start, ev.end, CONF_IMPLIED)
    m = re.search(r"(?<!\d)(\d{1,2})\s*(?:[xх]\s*)?(?:порт\w*|выход\w*)\s*(?:poe|пое)?", t, re.IGNORECASE)
    if m:
        _add_int(col, "poe_ports", m, 1, CONF_PATTERN)
    m = re.search(r"(?:выход\w*|output)[^0-9]{0,15}(\d{1,2}(?:[.,]\d)?)\s?(в|v)(?![\w])", t, re.IGNORECASE) \
        or re.search(r"(?<![\d.,])(5|9|12|24|48)\s?(в|v)\s*(?:dc)?(?![\w])", t, re.IGNORECASE)
    if m:
        _add_quantity(col, "supply_voltage", m, 1, 2, CONF_PATTERN)
    _ports_speed(col)


# Схемы артикулов (знание о производителе → CONF_IMPLIED):
#   D-Link DMC-<F|G><дальность, км?><SC|LC|ST>[-BXD|-BXU]: F — 100 Мбит/с, G — 1 Гбит/с, BX — одно волокно (BiDi);
#          DMC-F02SC / DMC-G02SC — многомод (2 км и 550 м), остальные — одномод
#   TP-Link MC<1|2><x><x><CM|CS|L>: 1xx — 100 Мбит/с, 2xx — 1 Гбит/с; CM — многомод, CS — одномод, L — слот SFP;
#          MC111CS / MC112CS — WDM (BiDi)
_DLINK_MC_RE = re.compile(r"(?<![A-Z0-9])DMC-(F|G)(\d{2})(SC|LC|ST)(?:-(BX[DU]))?", re.IGNORECASE)
_TPLINK_MC_RE = re.compile(r"(?<![A-Z0-9])MC([12])(\d)(\d)(CM|CS|L)(?![A-Z0-9])", re.IGNORECASE)


def _mc_model_codes(col: _Collector) -> None:
    t = col.text
    m = _DLINK_MC_RE.search(t)
    if m:
        col.add("data_rate", 100.0 if m.group(1).upper() == "F" else 1000.0, m.start(), m.end(), CONF_IMPLIED)
        col.add("connector", m.group(3).lower() if m.group(3).lower() in ("sc", "lc") else "sc", m.start(), m.end(), CONF_IMPLIED)
        dist = int(m.group(2))
        col.add("fiber_mode", "mm" if dist <= 2 and not m.group(4) else "sm", m.start(), m.end(), CONF_IMPLIED)
        if dist > 2:
            col.add("reach", dist * 1000.0, m.start(), m.end(), CONF_IMPLIED)
        if m.group(4):
            col.add("bidi", True, m.start(), m.end(), CONF_IMPLIED)
            col.add("wavelength_tx", 1310.0 if m.group(4).upper() == "BXU" else 1550.0, m.start(), m.end(), CONF_IMPLIED)
    m = _TPLINK_MC_RE.search(t)
    if m and re.search(r"tp-?link", t, re.IGNORECASE):
        col.add("data_rate", 100.0 if m.group(1) == "1" else 1000.0, m.start(), m.end(), CONF_IMPLIED)
        kind = m.group(4).upper()
        if kind == "L":
            col.add("connector", "sfp_slot", m.start(), m.end(), CONF_IMPLIED)
        else:
            col.add("fiber_mode", "mm" if kind == "CM" else "sm", m.start(), m.end(), CONF_IMPLIED)
        if m.group(0).upper() in ("MC111CS", "MC112CS"):
            col.add("bidi", True, m.start(), m.end(), CONF_IMPLIED)


def _media_converter(col: _Collector) -> None:
    _mc_model_codes(col)
    _sfp(col)                # скорость, волокно, длина волны, разъём, дальность, BiDi, DDM, температура
    # у конвертера всегда есть медный порт: RJ-45 — не оптический разъём; «100M»/«1000M» — скорость, не метры
    col.items["connector"] = [e for e in col.items.get("connector", []) if e.value != "rj45"]
    col.items["reach"] = [e for e in col.items.get("reach", [])
                          if not re.fullmatch(r"(?:10/)?(?:10|100|1000)\s?m", e.value_raw.strip(), re.IGNORECASE)]
    for k in ("connector", "reach"):
        if not col.items[k]:
            del col.items[k]
    m = re.search(r"(?<![\w])(?:wdm|bidi|одно волокно|одноволоконн\w*)(?![\w])", col.text, re.IGNORECASE)
    if m:
        col.add("bidi", True, m.start(), m.end(), CONF_EXPLICIT)
    _ports_speed(col)
    if not col.has("data_rate") and col.has("port_speed_max"):
        ev = col.items["port_speed_max"][0]
        col.add("data_rate", ev.value, ev.start, ev.end, CONF_IMPLIED)


def _psu(col: _Collector) -> None:
    t = col.text
    m = re.search(r"(?<![\d.,])(\d{1,2}(?:[.,]\d)?)\s?(в|v)(?![\w])", t, re.IGNORECASE)
    if m:
        _add_quantity(col, "supply_voltage", m, 1, 2)
    m = re.search(r"(?<![\d.,])(\d{1,2}(?:[.,]\d{1,2})?)\s?(а|a|ампер\w*)(?![а-яёa-z])", t, re.IGNORECASE)
    if m:
        _add_quantity(col, "output_current", m, 1, 2)
    m = re.search(r"(?<!\d)(\d{1,2})\s*(?:-?\s*х\s*)?(?:канал\w*|выход\w*|ch)(?![\w])", t, re.IGNORECASE)
    if m:
        _add_int(col, "psu_outputs", m, 1)
    m = re.search(r"(?:под|с|для)\s+(?:акб|аккумулятор\w*)|резервн\w* питани\w*|бесперебойн\w*|(?<![\w])ббп(?![\w])", t, re.IGNORECASE)
    if m and not _NEGATION_RE.search(t[max(0, m.start() - 6):m.start()]):
        col.add("psu_battery", True, m.start(), m.end(), CONF_EXPLICIT)


_HANDLERS = {
    "net.wifi": _wifi,
    "net.poe": _poe_device,
    "net.media_converter": _media_converter,
    "cctv.analog_camera": _analog_camera,
    "cctv.dvr": _dvr,
    "power.psu": _psu,
    "net.sfp": _sfp,
    "net.switch": _switch,
    "cctv.ip_camera": _camera,
    "cctv.nvr": _nvr,
    "storage.hdd": _hdd,
    "cable.twisted_pair": _cable,
}


def extract(text: str, category_code: str) -> list[Extraction]:
    """Извлекает ТТХ категории из описания. Текст очищается внутри;
    позиции evidence относятся к clean_text(text)."""
    clean = clean_text(text)
    allowed = {ca.attribute for ca in category(category_code).attributes}
    col = _Collector(clean, allowed)
    handler = _HANDLERS.get(category_code)
    if handler is not None:
        handler(col)
    return col.result()


def as_dict(extractions: Iterable[Extraction]) -> dict[str, Value]:
    return {e.code: e.value for e in extractions}
