"""Очистка текста описаний и нормализация артикулов."""

from __future__ import annotations

import html
import re
import unicodedata

# Кириллические буквы, неотличимые от латинских. В прайсах артикул
# DS-2CD1023G0-IU часто набран с кириллической «С» — для сравнения
# артикулов такие буквы заменяются латинскими двойниками.
_HOMOGLYPHS = str.maketrans({
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O",
    "Р": "P", "С": "C", "Т": "T", "У": "Y", "Х": "X",
    "а": "a", "е": "e", "к": "k", "м": "m", "о": "o", "р": "p", "с": "c",
    "у": "y", "х": "x",
})

_TAG_RE = re.compile(r"<[^>]+>")
_CYR_POE_RE = re.compile(r"(?<![\w])[РP][оo][ЕE](\+*)(?![\w])", re.IGNORECASE)
_SPACE_RE = re.compile(r"\s+")
_MPN_DROP_RE = re.compile(r"[\s\-_/.]+")
_DASHES = str.maketrans({"‐": "-", "‑": "-", "‒": "-", "–": "-",
                         "—": "-", "−": "-", "×": "x"})


def clean_text(raw: str | None) -> str:
    """HTML → текст, NFKC, единые тире и знак «×» → «x», схлопнутые пробелы.

    Длина и порядок символов сохраняются настолько, насколько возможно:
    по очищенному тексту ищутся цитаты-обоснования (evidence).
    """
    if not raw:
        return ""
    text = html.unescape(raw)
    text = _TAG_RE.sub(" ", text)
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(_DASHES)
    text = text.replace(" ", " ")
    # «РоЕ», «РОЕ» — латинское PoE, набранное кириллицей (встречается в реальных прайсах)
    text = _CYR_POE_RE.sub(lambda m: "PoE" + m.group(1), text)
    return _SPACE_RE.sub(" ", text).strip()


def _looks_like_mixed_code(token: str) -> bool:
    has_latin = any("A" <= ch.upper() <= "Z" for ch in token)
    has_digit = any(ch.isdigit() for ch in token)
    return has_latin or has_digit


def mpn_norm(mpn: str | None) -> str:
    """Артикул для сравнения: верхний регистр, кириллица-двойники → латиница,
    без пробелов, дефисов, подчёркиваний, точек и слэшей.

    >>> mpn_norm("DS-2СD1023G0-IU")   # «С» кириллическая
    'DS2CD1023G0IU'
    """
    if not mpn:
        return ""
    text = unicodedata.normalize("NFKC", mpn).strip()
    text = text.translate(_HOMOGLYPHS)
    return _MPN_DROP_RE.sub("", text).upper()


def fix_homoglyphs_in_codes(text: str) -> str:
    """Заменяет кириллические двойники только внутри «кодовых» токенов
    (где есть латиница или цифры), не трогая обычные русские слова."""
    def repl(m: re.Match[str]) -> str:
        token = m.group(0)
        return token.translate(_HOMOGLYPHS) if _looks_like_mixed_code(token) else token
    return re.sub(r"[0-9A-Za-zА-Яа-яЁё\-+./]+", repl, text)


def parse_number(s: str) -> float:
    """'1,25' → 1.25; '1 000' → 1000.0."""
    return float(s.replace(" ", "").replace(" ", "").replace(",", "."))


def normalize_for_match(text: str) -> str:
    """Форма для нечёткого поиска цитаты: нижний регистр, без пунктуации, ё→е."""
    text = clean_text(text).lower().replace("ё", "е")
    text = fix_homoglyphs_in_codes(text)
    text = re.sub(r"[^\w+.]+", " ", text)
    return _SPACE_RE.sub(" ", text).strip()
