"""Bounded, explainable CCTV procurement pilot. No generated prices or inferred specs."""
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from itertools import combinations, product as cartesian
import json
import math
from pathlib import Path
import re
import time

from pydantic import BaseModel, ConfigDict, Field, model_validator


FACTS_PATH = Path(__file__).resolve().parent.parent / 'data' / 'kit_facts.json'
LABELS = {'camera': 'IP-камеры 2 Мп / 2.8 мм', 'switch': 'PoE-коммутатор',
          'recorder': 'Сетевой регистратор', 'disk': 'Диск для записи',
          'cable': 'Медный кабель Cat5e для помещения', 'connector': 'Разъёмы RJ-45'}
EXCLUSIONS = ['Монтаж, доставка и настройка сети не включены в цену.',
              'Крепёж, коробки, кабель-каналы, ИБП и монитор подбираются после осмотра объекта.',
              'Схема рассчитана на внутреннюю проводку и локальную запись. Удалённый доступ не рассчитан.',
              'Подбор оптики, распознавания лиц и номеров требует плана объекта; 2 Мп / 2.8 мм — выбранный класс пилота.']


class KitRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    cameras: int = Field(4, ge=1, le=16)
    cable_m: float = Field(80, ge=1, le=2000)
    longest_run_m: float | None = Field(None, gt=0, le=2000)
    archive_days: int = Field(7, ge=1, le=365)
    bitrate_mbps: float = Field(4, ge=0.1, le=16)
    max_stores: int = Field(2, ge=1, le=3)
    budget: float | None = Field(None, gt=0, le=10000000)
    existing_recorder: str = Field('', max_length=160)

    @model_validator(mode='after')
    def coherent_lengths(self):
        if self.longest_run_m is not None:
            if self.longest_run_m > self.cable_m or self.longest_run_m * self.cameras < self.cable_m:
                raise ValueError('Самая длинная линия должна быть не короче средней и не длиннее общей длины кабеля.')
        return self


class KitText(BaseModel):
    model_config = ConfigDict(extra='forbid')
    text: str = Field(min_length=1, max_length=2000)


def parse_kit_text(text: str) -> dict:
    """Extract only explicit quantities; always ask the user to review the form."""
    normalized = text.lower().replace('ё', 'е')
    for word, number in {'одну': '1', 'две': '2', 'три': '3', 'четыре': '4', 'пять': '5',
                         'шесть': '6', 'семь': '7', 'восемь': '8'}.items():
        normalized = re.sub(rf'\b{word}\b', number, normalized)
    fields = {}
    patterns = {
        'cameras': r'(\d+)\s*(?:ip[ -]*)?камер',
        'cable_m': r'(\d+(?:[.,]\d+)?)\s*(?:м\b|метр\w*)\s*(?:общ\w*\s+)?кабел',
        'longest_run_m': r'(?:самая длинная линия|максимальная линия|линия до)\D{0,6}(\d+(?:[.,]\d+)?)\s*(?:м\b|метр)',
        'archive_days': r'(?:архив\w*|запис\w*)\s*(?:на\s*)?(\d+)\s*(?:дн|день|дня|сут)',
        'max_stores': r'(?:максимум|не более|до)\s*(\d+)\s*магазин',
        'bitrate_mbps': r'(\d+(?:[.,]\d+)?)\s*(?:мбит|mbps)',
    }
    for name, pattern in patterns.items():
        match = re.search(pattern, normalized)
        if match:
            value = float(match[1].replace(',', '.'))
            fields[name] = int(value) if name in {'cameras', 'archive_days', 'max_stores'} else value
    budget = re.search(r'(?:бюджет\s*(?:до\s*)?|до\s+)(\d[\d ]*(?:[.,]\d+)?)\s*(тыс\w*|[кk]\b|руб\w*|₽)', normalized)
    if budget:
        fields['budget'] = float(budget[1].replace(' ', '').replace(',', '.')) * (1000 if budget[2].startswith(('тыс', 'к', 'k')) else 1)
    existing = re.search(r'(?:регистратор (?:уже )?есть|есть регистратор)\s*[:—-]?\s*([^,;\n]*)', text, re.I)
    if existing:
        fields['existing_recorder'] = existing[1].strip() or 'Модель не указана'
    warnings = ['Распознаны только перечисленные поля. Проверьте их; остальные значения формы — допущения.']
    if re.search(r'улиц|наруж|wifi|wi-fi|вай.?фай|удален|без провод', normalized):
        warnings.append('В запросе есть условия вне пилота: здесь только внутренняя проводка PoE и локальная запись.')
    if not fields:
        warnings.append('Не удалось извлечь параметры. Заполните поля ниже вручную.')
    return {'fields': fields, 'warnings': warnings}


def profiles():
    return json.loads(FACTS_PATH.read_text(encoding='utf-8'))['profiles']


def match_profile(title: str, profile: dict) -> bool:
    # Preserve SKU suffixes and separators: S3/H must never match S3/H-8P or another revision.
    normalized = title.upper().replace('Ё', 'Е')
    token = profile['model'].upper()
    if profile.get('kind') in {'camera', 'switch', 'recorder', 'disk'}:
        prefix = normalized.split(token)[0]
        if re.search(r'\b(?:БЛОК ПИТАНИЯ|АДАПТЕР|КРОНШТЕЙН|КОРПУС|КРЫШКА|КРЕПЛЕНИЕ|МУЛЯЖ|ИНСТРУКЦИЯ|КАБЕЛЬ)\b', prefix):
            return False
    return bool(re.search(r'(?<![\w/-])' + re.escape(token) + r'(?![\w/-])', normalized)) and (
        not profile.get('brand') or profile['brand'].casefold() in title.casefold())


def eligible_offer(offer, quantity: int, now: datetime) -> bool:
    if offer.is_demo or offer.source == 'demo' or offer.currency != 'RUB' or not math.isfinite(offer.price) or offer.price <= 0:
        return False
    if offer.availability != 'in_stock' or (offer.quantity is not None and offer.quantity < quantity):
        return False
    try:
        stamp = datetime.fromisoformat(offer.updated_at.replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            return False
        return now - timedelta(days=7) <= stamp <= now + timedelta(minutes=5)
    except (ValueError, TypeError):
        return False


def need_quantities(req: KitRequest) -> dict:
    # One separate 3m switch-to-NVR link, 10% cable reserve, two spare plugs.
    return {'camera': req.cameras, 'switch': 1, 'recorder': 1, 'disk': 1,
            'cable': math.ceil((req.cable_m + 3) * 1.1), 'connector': req.cameras * 2 + 2 + 2}


def archive_tb(req: KitRequest) -> float:
    # Decimal TB, continuous recording, per-camera TOTAL stream bitrate, 20% allowance.
    return req.cameras * req.bitrate_mbps * 1e6 / 8 * 86400 * req.archive_days / 1e12 * 1.2


def check(name: str, outcome: bool | None, detail: str) -> dict:
    return {'name': name, 'status': 'unknown' if outcome is None else ('pass' if outcome else 'fail'), 'detail': detail}


def technical_checks(req: KitRequest, selected: dict) -> list[dict]:
    f = {kind: value['profile']['facts'] for kind, value in selected.items()}
    camera, switch, recorder, disk = (f.get(k, {}) for k in ('camera', 'switch', 'recorder', 'disk'))
    checks = []
    ports = switch.get('poe_ports')
    checks.append(check('Порты для камер и регистратора', ports >= req.cameras and switch.get('uplink_ports', 0) >= 1 if ports is not None else None,
                        f'Нужно {req.cameras} PoE-портов + 1 uplink; в выбранном коммутаторе {ports if ports is not None else "?"} + {switch.get("uplink_ports", "?")}.' ))
    standard = camera.get('poe_standard')
    checks.append(check('Стандарт питания PoE', standard in switch.get('poe_standards', []) if standard and switch else None,
                        'Совпадение IEEE-стандарта камеры и коммутатора.' if standard else 'Продавец указал PoE у камеры, но не IEEE-стандарт. Нужен паспорт точной модификации.'))
    watts, budget = camera.get('max_poe_w'), switch.get('poe_budget_w')
    load = req.cameras * watts * 1.25 if watts is not None else None
    checks.append(check('Мощность PoE с резервом 25%', load <= budget and watts * 1.25 <= switch.get('port_power_w', 0) if load is not None and budget is not None else None,
                        f'Нужно {load:.1f} Вт с резервом; доступно {budget} Вт.' if load is not None and budget is not None else f'Бюджет коммутатора: {budget if budget is not None else "?"} Вт. Максимальное потребление камеры не подтверждено; нельзя подтвердить питание всех камер.'))
    channels, throughput = recorder.get('channels'), recorder.get('input_mbps')
    checks.append(check('Каналы и поток записи', channels >= req.cameras and throughput >= req.cameras * req.bitrate_mbps * 1.2 if channels is not None and throughput is not None else None,
                        f'Нужно {req.cameras} каналов, поток с резервом {req.cameras * req.bitrate_mbps * 1.2:g} Мбит/с. Регистратор: {channels if channels is not None else "?"} каналов / {throughput if throughput is not None else "?"} Мбит/с.'))
    common = set(camera.get('profiles', [])) & set(recorder.get('profiles', []))
    checks.append(check('Общий профиль видеопотока', bool(common) if camera.get('profiles') and recorder.get('profiles') else None,
                        'Заявлен общий ONVIF ' + '/'.join(sorted(common)) + '. Запись, звук и события на конкретных прошивках требуют проверки.' if common else 'Не подтверждён общий протокол камеры и регистратора.'))
    checks.append(check('Длина каждой линии', req.longest_run_m <= 90 if req.longest_run_m is not None else None,
                        f'Самая длинная трасса: {req.longest_run_m:g} м. В пилоте предел 90 м без патч-кордов; длинные трассы требуют другого проекта.' if req.longest_run_m is not None else 'Укажите длину самой длинной трассы. Общая длина кабеля не заменяет эту проверку.'))
    capacity, maximum = disk.get('capacity_tb'), recorder.get('max_disk_tb')
    checks.append(check('Объём и интерфейс диска', capacity >= archive_tb(req) and capacity <= maximum and disk.get('interface') == recorder.get('disk_interface') if capacity is not None and maximum is not None else None,
                        f'Расчёт {archive_tb(req):.2f} ТБ; выбран {capacity if capacity is not None else "?"} ТБ; предел NVR {maximum if maximum is not None else "?"} ТБ. Непрерывная запись, {req.bitrate_mbps:g} Мбит/с на камеру, запас 20%; фактический срок зависит от настроек.'))
    checks.append(check('Кабель и контакты разъёмов', None,
                        'Для сметы выбран медный Cat5e. Тип жил, диаметр, совместимость контактов и способ заделки нужно подтвердить перед покупкой.'))
    return checks


def build_kit(req: KitRequest, products: list, sellers: list, fact_profiles: list | None = None, now: datetime | None = None) -> dict:
    started = time.perf_counter()
    now = now or datetime.now(timezone.utc)
    fact_profiles = fact_profiles if fact_profiles is not None else profiles()
    seller_map = {s.id: s for s in sellers}
    needed = need_quantities(req)
    active_kinds = list(needed)
    existing = None
    if req.existing_recorder.strip():
        active_kinds.remove('recorder')
        profile = next((p for p in fact_profiles if p['kind'] == 'recorder' and match_profile(req.existing_recorder, p)), None)
        existing = {'profile': profile or {'model': req.existing_recorder, 'facts': {}, 'source': '', 'source_name': 'Модель пользователя', 'evidence': 'В базе характеристик модели нет.'}}
    options = {kind: [] for kind in active_kinds}
    rejected = []
    for item in products:
        profile = next((p for p in fact_profiles if match_profile(item.title, p)), None)
        if not profile or profile['kind'] not in options:
            continue
        kind, facts = profile['kind'], profile['facts']
        # Capacity is a mandatory requirement; never substitute a disk too small for the archive.
        if kind == 'disk' and facts.get('capacity_tb', 0) < archive_tb(req):
            continue
        pack = facts.get('pack_size', 1)
        count = math.ceil(needed[kind] / pack)
        for offer in item.offers:
            if offer.seller_id not in seller_map or not eligible_offer(offer, count, now):
                continue
            options[kind].append({'kind': kind, 'label': LABELS[kind], 'title': item.title, 'model': profile['model'],
                                  'quantity': count, 'unit': 'уп.' if pack > 1 else 'шт',
                                  'pack_size': pack, 'required_units': needed[kind], 'supplied_units': count * pack,
                                  'base_unit': facts.get('unit', 'шт'), 'price': offer.price, 'total': round(offer.price * count, 2),
                                  'offer': asdict(offer), 'seller': asdict(seller_map[offer.seller_id]), 'profile': profile})
    # Collapse repeated copies of one SKU/store to the cheapest offer. No alternatives are dropped by price alone.
    for kind, items in options.items():
        unique = {}
        for item in sorted(items, key=lambda x: (x['total'], x['title'])):
            unique.setdefault((item['model'], item['seller']['id']), item)
        options[kind] = list(unique.values())
    relevant_stores = sorted({item['seller']['id'] for items in options.values() for item in items})
    plans, partials = [], []
    seen = set()
    for size in range(1, min(req.max_stores, len(relevant_stores)) + 1):
        for store_set in combinations(relevant_stores, size):
            # Each hardware SKU combination gets checked together; cheap but incompatible options cannot win.
            candidates = [[v for v in options[k] if v['seller']['id'] in store_set] or [None] for k in active_kinds]
            # Accessory compatibility is explicitly unknown; choose cheapest pack totals, not unit prices.
            for i, kind in enumerate(active_kinds):
                if kind in {'cable', 'connector'} and candidates[i][0] is not None:
                    candidates[i] = [min(candidates[i], key=lambda x: x['total'])]
            for values in cartesian(*candidates):
                selected = {k: v for k, v in zip(active_kinds, values) if v is not None}
                signature = tuple(sorted(v['offer']['id'] for v in selected.values()))
                if signature in seen:
                    continue
                seen.add(signature)
                hardware = {**selected, **({'recorder': existing} if existing else {})}
                checks = technical_checks(req, hardware)
                failures = [c for c in checks if c['status'] == 'fail']
                if failures:
                    for failure in failures:
                        if failure not in rejected:
                            rejected.append(failure)
                    continue
                total = round(sum(v['total'] for v in selected.values()), 2)
                missing = [LABELS[k] for k in active_kinds if k not in selected]
                shops = sorted({v['seller']['id'] for v in selected.values()})
                plan = {'lines': list(selected.values()), 'subtotal': total, 'price_complete': not missing,
                        'missing': missing, 'checks': checks, 'stores': [asdict(seller_map[s]) for s in shops],
                        'within_budget': (total <= req.budget) if req.budget is not None and not missing else None,
                        'over_budget': round(max(0, total - req.budget), 2) if req.budget is not None else None,
                        'status': 'requires_confirmation',
                        'quantity_confirmed': all(v['offer']['quantity'] is not None for v in selected.values()),
                        'existing_recorder': req.existing_recorder.strip()}
                (partials if missing else plans).append(plan)
    # Comparable, fully priced bills of materials first. At most one cheapest plan per actual store set.
    best = {}
    for plan in sorted(plans, key=lambda p: (p['subtotal'], len(p['stores']))):
        best.setdefault(tuple(s['id'] for s in plan['stores']), plan)
    plans = list(best.values())[:3]
    partial = min(partials, key=lambda p: (len(p['missing']), p['subtotal'])) if partials and not plans else None
    if not plans and partial is None and not rejected:
        partial = {'lines': [], 'subtotal': 0, 'price_complete': False, 'missing': [LABELS[k] for k in active_kinds],
                   'checks': technical_checks(req, {'recorder': existing} if existing else {}), 'stores': [],
                   'within_budget': None, 'over_budget': None, 'status': 'incomplete', 'quantity_confirmed': False,
                   'existing_recorder': req.existing_recorder.strip()}
    status = 'priced' if plans else ('incomplete' if partial else 'blocked')
    if plans and req.budget and all(not p['within_budget'] for p in plans):
        status = 'over_budget'
    result = {'scenario': 'indoor_poe_cctv', 'requirements': req.model_dump(), 'status': status,
              'plans': plans, 'partial': partial, 'rejected_checks': rejected,
              'generated_at': now.isoformat(), 'elapsed_ms': round((time.perf_counter() - started) * 1000),
              'coverage': {'catalog_products': len(products), 'profiled_models': len(fact_profiles),
                           'eligible_offers': sum(len(v) for v in options.values()), 'eligible_stores': len(relevant_stores)},
              'calculation': {'archive_tb': round(archive_tb(req), 3), 'cable_m': needed['cable'],
                              'connectors': needed['connector'], 'uplink_cable_m': 3},
              'assumptions': ['Камеры одного класса: 2 Мп, объектив 2.8 мм. Внутренняя проводка.',
                              'Общая длина камерных трасс + 3 м к регистратору + 10% запаса кабеля.',
                              'По два разъёма на каждую линию, включая регистратор, и два запасных.',
                              f'Архив: непрерывная запись {req.archive_days} дней при {req.bitrate_mbps:g} Мбит/с на камеру, запас 20%.',
                              'Цена только для найденных позиций; учитывается целая упаковка. Остаток остаётся у покупателя.',
                              'Используются реальные предложения «в наличии» с ценой не старше 7 дней; остаток на складе может быть неизвестен.'],
              'exclusions': EXCLUSIONS,
              'scope_note': 'Сравнение только среди моделей с внесёнными характеристиками и предложений подключённого каталога; это не поиск по всему рынку.'}
    return result


def estimate_text(result: dict) -> str:
    lines = ['SearchFast · смета оборудования для IP-видеонаблюдения',
             f'Сформировано: {result["generated_at"]}',
             'Предварительная смета. Совместимость и наличие требуют подтверждения.', result['scope_note'], '']
    plan = next(iter(result['plans']), result['partial'])
    if plan:
        lines.append('Найденные позиции:' if not plan['price_complete'] else 'Оборудование и расходные материалы:')
        for row in plan['lines']:
            lines.extend([f'{row["label"]}: {row["title"]}',
                          f'{row["quantity"]} {row["unit"]} × {row["price"]:g} = {row["total"]:g} руб.; поставляется {row["supplied_units"]} {row["base_unit"]}',
                          f'{row["seller"]["name"]} · {row["seller"]["address"]}',
                          f'Цена проверена: {row["offer"]["updated_at"]}; {row["offer"]["url"]}',
                          f'Характеристики: {row["profile"]["source"]}', ''])
        lines.append(f'{"Сумма позиций" if plan["price_complete"] else "Неполная сумма"}: {plan["subtotal"]:g} руб.')
        if plan['existing_recorder']:
            lines.append('Регистратор пользователя: ' + plan['existing_recorder'] + '. В цену не включён; диск рассчитывается отдельно.')
        if plan['missing']:
            lines.append('Не найдены: ' + ', '.join(plan['missing']))
        if plan['over_budget']:
            lines.append(f'Превышение бюджета: {plan["over_budget"]:g} руб.')
        lines.append('Количество на складе: ' + ('указано в источниках.' if plan['quantity_confirmed'] else 'подтвердить у продавцов.'))
        for c in plan['checks']:
            lines.append(f'{c["status"]} · {c["name"]}: {c["detail"]}')
    for c in result['rejected_checks']:
        lines.append('Отклонено · ' + c['name'] + ': ' + c['detail'])
    lines.extend(['', 'Допущения:', *result['assumptions'], '', 'Вне сметы:', *result['exclusions']])
    return '\n'.join(lines) + '\n'
