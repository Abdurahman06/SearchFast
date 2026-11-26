"""Валидация извлечённых значений (прежде всего — ответов LLM).

Каждое значение проверяется на:
    unknown_attribute — атрибута нет в категории;
    no_evidence       — цитаты нет в исходном тексте (главный фильтр галлюцинаций);
    value_mismatch    — число из ответа не встречается в цитате;
    bad_unit          — единица не относится к измерению атрибута;
    bad_type          — значение не приводится к типу атрибута;
    bad_enum          — значение не сопоставилось со справочником;
    out_of_range      — после перевода в базовую единицу вне [min, max].
Невалидные значения не отбрасываются молча: их доля — метрика главы 3.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .dictionary import Attribute, attribute, category
from .extract_rules import Extraction, Value
from .text import clean_text, normalize_for_match, parse_number
from .units import to_base, unit_by_alias

STATUSES = ("ok", "unknown_attribute", "no_evidence", "value_mismatch",
            "bad_unit", "bad_type", "bad_enum", "out_of_range")

FUZZY_TOKEN_SHARE = 0.85   # доля токенов цитаты, которые должны найтись в тексте


@dataclass(frozen=True)
class Validated:
    status: str
    extraction: Extraction | None      # заполнено и при ошибках, если значение удалось разобрать
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def _locate_evidence(evidence: str, source_clean: str) -> tuple[bool, int, int, float]:
    """(найдена, start, end, множитель уверенности)."""
    if not evidence or not evidence.strip():
        return False, -1, -1, 0.0
    ev_clean = clean_text(evidence)
    pos = source_clean.lower().find(ev_clean.lower())
    if pos >= 0:
        return True, pos, pos + len(ev_clean), 1.0
    ev_n, src_n = normalize_for_match(evidence), normalize_for_match(source_clean)
    if ev_n and ev_n in src_n:
        return True, -1, -1, 0.95
    ev_tokens = ev_n.split()
    src_tokens = set(src_n.split())
    if not ev_tokens:
        return False, -1, -1, 0.0
    numeric = [t for t in ev_tokens if any(ch.isdigit() for ch in t)]
    if any(t not in src_tokens for t in numeric):
        return False, -1, -1, 0.0
    share = sum(1 for t in ev_tokens if t in src_tokens) / len(ev_tokens)
    if share >= FUZZY_TOKEN_SHARE:
        return True, -1, -1, 0.85
    return False, -1, -1, 0.0


def _number_in_text(num: float, text: str) -> bool:
    variants = {f"{num:g}", f"{num:g}".replace(".", ",")}
    if float(num).is_integer():
        variants.add(str(int(num)))
    for v in variants:
        if re.search(r"(?<![\d.,])" + re.escape(v) + r"(?![\d])", text):
            return True
    return False


def _enum_code(a: Attribute, raw: Any) -> str | None:
    s = str(raw).strip().lower()
    for v in a.values:
        if s in (v.code.lower(), v.label_ru.lower(), *(x.lower() for x in v.synonyms)):
            return v.code
    return None


def _to_bool(raw: Any) -> bool | None:
    if isinstance(raw, bool):
        return raw
    s = str(raw).strip().lower()
    if s in ("true", "да", "yes", "1", "есть"):
        return True
    if s in ("false", "нет", "no", "0", "отсутствует"):
        return False
    return None


def validate_value(code: str, value: Any, unit: str | None, evidence: str | None,
                   source_text: str, category_code: str, confidence: float = 0.8,
                   method: str = "llm") -> Validated:
    allowed = {ca.attribute for ca in category(category_code).attributes}
    if code not in allowed:
        return Validated("unknown_attribute", None, f"атрибут {code} не относится к {category_code}")
    a = attribute(code)
    src = clean_text(source_text)
    found, start, end, conf_mult = _locate_evidence(evidence or "", src)
    ev = evidence or ""

    parsed: Value
    unit_raw = unit
    status = "ok"
    detail = ""
    if a.data_type in ("number", "integer"):
        try:
            num = value if isinstance(value, (int, float)) and not isinstance(value, bool) else parse_number(str(value))
        except ValueError:
            return Validated("bad_type", None, f"{value!r} — не число")
        if a.data_type == "integer" and not float(num).is_integer():
            return Validated("bad_type", None, f"{value!r} — не целое")
        if a.dimension:
            u = unit_by_alias(unit or "", a.dimension)
            if u is None:
                return Validated("bad_unit", None, f"единица {unit!r} не из измерения {a.dimension}")
            parsed = to_base(float(num), u)
        else:
            parsed = float(num)
        if found and not _number_in_text(float(num), clean_text(ev)):
            status, detail = "value_mismatch", f"числа {num:g} нет в цитате"
        lo, hi = a.min_value, a.max_value
        if status == "ok" and ((lo is not None and parsed < lo) or (hi is not None and parsed > hi)):
            status, detail = "out_of_range", f"{parsed:g} вне [{lo}, {hi}]"
    elif a.data_type == "boolean":
        b = _to_bool(value)
        if b is None:
            return Validated("bad_type", None, f"{value!r} — не логическое значение")
        parsed = b
    elif a.data_type == "enum":
        raws = value if isinstance(value, (list, tuple)) else [value]
        if not a.is_multi and len(raws) != 1:
            return Validated("bad_type", None, f"{code}: ожидалось одно значение")
        codes = []
        for r in raws:
            c = _enum_code(a, r)
            if c is None:
                return Validated("bad_enum", None, f"{r!r} нет в справочнике {code}")
            if c not in codes:
                codes.append(c)
        parsed = tuple(codes) if a.is_multi else codes[0]
    else:
        parsed = str(value)

    if not found and status == "ok":
        status, detail = "no_evidence", "цитата не найдена в тексте"
    ext = Extraction(code, parsed, str(value), ev, start, end,
                     round(confidence * (conf_mult or 1.0), 4), unit_raw, method)
    return Validated(status, ext, detail)


def validate_llm_payload(payload: dict, source_text: str, category_code: str,
                         confidence: float = 0.8) -> list[Validated]:
    """Ответ LLM формата {"attributes": [{"code","value","unit","evidence"}, ...]}."""
    out = []
    for item in payload.get("attributes", []):
        out.append(validate_value(item.get("code", ""), item.get("value"), item.get("unit"),
                                  item.get("evidence"), source_text, category_code, confidence))
    return out
