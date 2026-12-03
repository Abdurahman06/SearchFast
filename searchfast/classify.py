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
    # --- расширение каталога: товары монтажника (до общих правил коммутаторов и камер)
    Rule("net.media_converter", _r(r"медиа-?конвертер|media ?converter"), _r(r"hdmi|vga|usb|аудио|кронштейн")),
    Rule("net.poe", _r(r"poe[- ]?(?:инжектор|сплиттер|удлинител|экстендер|extender|injector|splitter|репитер)"
                       r"|(?:инжектор|сплиттер|удлинител\w*|экстендер)\w*[^.;]{0,30}(?:poe|пое)"),
         _r(r"коммутатор|switch|кабел|антенн|камер|регистратор")),
    Rule("power.psu", _r(r"^\s*(?:импульсн\w*\s+|стабилизированн\w*\s+|резервирован\w*\s+)?блок\w* питани|^\s*источник\w* (?:вторичного |бесперебойного |резервного )?питани"),
         _r(r"atx|(?<![\w])пк(?![\w])|компьютер|ноутбук|игров|корпус|для телефон|зарядн|usb|power ?bank|сервер")),
    Rule("net.wifi", _r(r"роутер|маршрутизатор|точк\w* доступа|access point|mesh[- ]?систем|wi-?fi[- ]?мост|радиомост"),
         _r(r"кронштейн|антенн|адаптер|кабел|блок питания|фрезер|муляж|для авто|usb|чехол")),
    Rule("cctv.dvr", _r(r"(?:видео)?регистратор[^.;]{0,60}(?:ahd|tvi|cvi|гибридн|аналогов|xvr|dvr|4\s?в\s?1)"
                        r"|гибридн\w*\s+(?:видео)?регистратор|(?<![\w])(?:xvr|dvr)(?![\w])"),
         _r(r"автомобил|для авто|авто(?![\w])|зеркал|видеорегистратор\s+\d-?камерн|экшн")),
    Rule("cctv.analog_camera", _r(r"(?:ahd|tvi|cvi|hdcvi|hd-tvi|hd-cvi|аналогов\w*|мультиформатн\w*)[- ]?(?:видео)?камер"
                                  r"|(?:видео)?камер\w*[^.;]{0,40}(?:(?<![\w])ahd|(?<![\w])tvi|(?<![\w])cvi|hdcvi|4\s?в\s?1)"),
         _r(r"(?<![\w])ip(?![\w])|ip-|муляж|кронштейн|бокс для|кожух|регистратор|автомобил|заднего вида|для авто")),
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
