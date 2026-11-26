"""Определение категории по названию и описанию (этап E3, метод rules).

Категории в каталогах магазинов шумные: «switch» у игрового магазина — это
игры для Nintendo Switch, «Purple» — цвет iPad. Поэтому правило = обязательные
слова + стоп-слова. Если ни одно правило не сработало — None (товар вне
предметной области), а не догадка.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Rule:
    category: str
    include: re.Pattern[str]
    exclude: re.Pattern[str] | None = None


def _r(p: str) -> re.Pattern[str]:
    return re.compile(p, re.IGNORECASE)


RULES: tuple[Rule, ...] = (
    Rule("net.sfp", _r(r"(?<![\w])(sfp\+?|sfp28|qsfp\+?|qsfp28)[-\s]?(модул|трансивер)|модул\w*\s+(sfp|qsfp)|трансивер|оптическ\w* модул"
                       r"|(?<![\w])sfp\+?-(?:1\.?25g|10g|25g)"),
         _r(r"direct attach|(?<![\w])dac(?![\w])|кабел|aoc|коммутатор")),
    Rule("cctv.nvr", _r(r"видеорегистратор|(?<![\w])nvr(?![\w])|ip-?регистратор"),
         _r(r"автомобил|авто(?![\w])|зеркал|для авто|xvr|dvr|гибридн|ahd|аналогов")),
    Rule("cctv.ip_camera", _r(r"ip[- ]?камер|ip[- ]видеокамер|видеокамер\w*\s+ip(?![\w])|камера\s+видеонаблюдения\s+ip|сетевая камера"),
         _r(r"аналогов|ahd|tvi|cvi|муляж|кронштейн|бокс для|кожух")),
    Rule("net.switch", _r(r"коммутатор|(?:смарт-|не)?управляем\w*\s+(?:l2\+?\s+|poe\s+)?\d{1,2}[- ]?порт"),
         _r(r"nintendo|switch 2|kvm|игр[аы]|автомат|выключател|переключател|hdmi|usb[- ]?(хаб|hub)|медиаконвертер|media ?converter")),
    Rule("storage.hdd", _r(r"ж[её]стк\w*\s+диск|(?<![\w])hdd\s+\d"),
         _r(r"б/у|recertified|восстановлен|_rec\b|салазк|переходник|кабел|корпус|бокс|адаптер|док-станц|контейнер|ssd|внешн")),
    Rule("cable.twisted_pair", _r(r"витая пара|(?:кабель|бухта).{0,40}(?:u/?utp|f/?utp|\butp\b|\bftp\b|кат\.?\s?5|cat\.?\s?5|кат\.?\s?6|cat\.?\s?6)"),
         _r(r"патч|patch|direct attach|sfp|hdmi|usb|силов|ввг|антенн|коакс|rg-?6|телефон")),
)


def classify(title: str, description: str = "") -> str | None:
    """Категория по названию; описание используется только как дополнительный контекст
    для стоп-слов (чтобы «совместим с коммутатором» в описании не делал товар коммутатором)."""
    t = title or ""
    for rule in RULES:
        if rule.include.search(t) and not (rule.exclude and rule.exclude.search(t)):
            return rule.category
    # Название — только код модели («Dahua DH-IPC-HFW2431SP-S-0280B»): тип товара магазины пишут
    # первой строкой описания («Уличная цилиндрическая IP-видеокамера…»). Берём только её —
    # дальше в описании бывает «совместим с коммутатором» и т. п.
    head = re.split(r"[\n.;]", (description or "").strip(), maxsplit=1)[0][:160]
    if head and head != t:
        for rule in RULES:
            if rule.include.search(head) and not (rule.exclude and rule.exclude.search(head) or rule.exclude and rule.exclude.search(t)):
                return rule.category
    return None
