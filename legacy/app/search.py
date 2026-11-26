import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

from .models import Offer, Product, Seller
from .normalization import normalize, tokens, iphone_model, memory_specs

BRANDS = ('lenovo', 'asus', 'acer', 'huawei', 'msi', 'apple', 'hp', 'tp-link',
          'd-link', 'mikrotik', 'samsung', 'kingston', 'xiaomi', 'hyperline',
          'bosch', 'makita', 'dewalt', 'einhell', 'зубр', 'интерскол', 'iek', 'ekf', 'legrand', 'wester', 'grundfos')
CATEGORIES = [
    ('drill', r'\b(?:шуруповерт\w*|дрел\w*|дриль|винтоверт\w*)\b'),
    ('rotary_hammer', r'\bперфоратор\w*'),
    ('grinder', r'\b(?:болгарк\w*|ушм|шлифмашин\w*)\b'),
    ('saw', r'\b(?:пил[аыуе]|бензопил\w*|электропил\w*|лобзик\w*)\b'),
    ('generator', r'\b(?:генератор\w*|электрогенератор\w*)\b'),
    ('welding', r'\bсварочн\w*\s+(?:аппарат\w*|инвертор\w*)'),
    ('pump', r'\bнасос\w*'),
    ('pressure_tank', r'\b(?:гидроаккумулятор\w*|гидробак\w*)\b'),
    ('mixer_tap', r'\bсмесител\w*'),
    ('valve', r'\b(?:кран\w*|вентил\w*|клапан\w*)\b'),
    ('plumbing_fitting', r'\b(?:фитинг\w*|муфт\w*|тройник\w*|сгон\w*)\b'),
    ('water_heater', r'\b(?:водонагревател\w*|бойлер\w*|кот[её]л\w*)\b'),
    ('radiator', r'\bрадиатор\w*'),
    ('socket', r'\bрозет\w*'),
    ('breaker', r'\b(?:автомат\w*\s+выключател\w*|дифавтомат\w*|узо)\b'),
    ('lighting', r'\b(?:ламп\w*|светильник\w*|прожектор\w*|люстр\w*)\b'),
    ('ventilation', r'\b(?:вентилятор\w*|вытяжк\w*)\b'),
    ('fastener', r'\b(?:саморез\w*|болт\w*|гайк\w*|дюбел\w*|анкер\w*|гвозд\w*)\b'),
    ('demolition_hammer', r'\bотбойн\w*\s+молот\w*'),
    ('hammer', r'\b(?:молоток|молотк[а-я]*|hammer)\b'),
    ('screwdriver', r'\b(?:отвертк[а-я]*|screwdriver)\b'),
    ('pliers', r'\b(?:плоскогубц[а-я]*|пассатиж[а-я]*|pliers)\b'),
    ('wrench', r'\b(?:(?:гаечн|разводн|рожков|накидн)\w*\s+ключ\w*|wrench)\b'),
    ('hand_tool', r'\bручн\w*\s+инструмент\w*'),
    ('measuring_tool', r'\b(?:мультиметр\w*|штангенциркул\w*|рулетк\w*|нивелир\w*)\b'),
    ('laptop', r'\b(?:ноут\w*|laptop|macbook)\b'),
    ('charger', r'\b(?:блочок|блочк\w*|блокчок|заряд\w*|адаптер\w*|charger)\b|блок\s+питания|power\s+adapter'),
    ('switch', r'\b(?:коммутатор\w*|свитч\w*|switch)\b'),
    ('router', r'\b(?:роутер\w*|маршрутизатор\w*|router)\b'),
    ('cable', r'\bкабел\w*|вит[а-я]+\s+пар[а-я]+|\bcable\b'),
    ('smartphone', r'\b(?:смартфон\w*|телефон\w*|iphone|galaxy|redmi|poco)\b'),
    ('tablet', r'\b(?:планшет\w*|ipad)\b'),
    ('headphones', r'\b(?:(?:galaxy|redmi)\s+buds|наушник[а-я]*|гарнитур[а-я]*|headphones?|headsets?|earphones?|earbuds?|airpods|earpods)\b'),
    ('ssd', r'\bssd\b|\bнакопител\w*'),
    ('battery', r'\b(?:аккумулятор(?:а|ы|ов|у|ом|е)?|батаре[яиюй]|battery)\b'),
    ('accessory', r'\b(?:сумк\w*|чех\w*|подставк\w*|клавиатур\w*|матриц\w*|амбушюр\w*|держател\w*|насадк\w*)\b'),
]
USES = {'игр': 'игры', 'учеб': 'учеба', 'работ': 'работа', 'программ': 'программирование',
        'монтаж': 'монтаж', 'легк': 'мобильность'}
CITIES = ('симферопол', 'севастопол', 'ялт', 'керч', 'феодос', 'москв', 'краснодар')
STOP = set(tokens('мне нужен нужна нужно нужны найти найди ищи ищу хочу купить пожалуйста товар товары '
                  'до от на за по для с со и или в во там чтобы это недорогой недорого дешевый '
                  'быстро лучше желательно рядом мной ближайший оригинал оригинальный оригинальная '
                  'новый новая новые бу б у только не менее больше бюджет цена рублей руб тысяч к '
                  'оперативная память озу ram ssd диск накопитель учеба работа программирование '
                  'игровой игры монтаж легкий порт порты скорость экран диагональ вес'))


@dataclass(slots=True)
class SearchCriteria:
    category: str | None = None
    max_price: float | None = None
    min_price: float | None = None
    min_ram_gb: int | None = None
    min_storage_gb: int | None = None
    min_screen_inches: float | None = None
    max_weight_kg: float | None = None
    brands: set[str] = field(default_factory=set)
    use_case: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    minimum_attributes: set[str] = field(default_factory=set)
    min_quantity: int | None = None
    city: str | None = None
    raw_query: str = ''
    terms: list[str] = field(default_factory=list)
    original_only: bool = False
    condition: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    radius_km: float | None = None
    sort: str = 'relevance'
    model_identifier: str | None = None


@dataclass(slots=True)
class SearchResult:
    product: Product
    score: float
    reasons: list[str]
    offer: Offer | None = None
    seller: Seller | None = None
    distance_km: float | None = None
    stale: bool = False


def detect_category(text: str) -> str | None:
    # Use the requested item's position, not the order of category patterns:
    # "наушники для ноутбука" and "чехол для наушников" are different goods.
    return product_category(text)


def product_category(title: str) -> str | None:
    """Classify the item itself before mentions of compatible devices."""
    q = normalize(title)
    if re.search(r'\b(?:флеш\w*|flash\s+drive)\b', q):
        return 'flash_drive'
    if re.search(r'\b(?:usbc|usb)\s+to\s+lightning\b', q):
        return 'cable'
    matches = [(match.start(), -len(match[0]), category) for category, pattern in CATEGORIES
               if (match := re.search(pattern, q))]
    return min(matches)[2] if matches else None


def parse_query(query: str) -> SearchCriteria:
    q = normalize(query)
    c = SearchCriteria(raw_query=query, category=detect_category(q))
    if c.category == 'smartphone':
        c.model_identifier = iphone_model(q)
    remainder = q

    def take(pattern):
        nonlocal remainder
        match = re.search(pattern, q)
        if match:
            remainder = remainder.replace(match[0], ' ')
        return match

    def number(value):
        return float(value.replace(' ', '').replace(',', '.'))

    amount = r'(\d+(?:[ ]\d{3})*(?:[.,]\d+)?)\s*(тыс\w*|к\b|₽|руб\w*)?'
    for prefix, field_name in [(r'до|не дороже|менее', 'max_price'), (r'от|дороже', 'min_price')]:
        for m in re.finditer(rf'\b(?:{prefix})\s+{amount}', q):
            tail = q[m.end():]
            if not m[2] and re.match(r'\s*(?:gb|tb|кг|дюйм|порт|мбит|гбит|w\b|вт|метр|м\b)', tail):
                continue
            value = number(m[1]) * (1000 if m[2] and m[2].startswith(('тыс', 'к')) else 1)
            setattr(c, field_name, value)
            remainder = remainder.replace(m[0], ' ')
            break

    for category, pattern in CATEGORIES:
        if category == c.category:
            # Family names are constraints too: "iPhone" must not match every phone.
            removable = {'smartphone': r'\b(?:смартфон\w*|телефон\w*)\b',
                         'tablet': r'\bпланшет\w*',
                         'accessory': r'(?!)',  # Keep the noun within this broad group.
                         'headphones': r'\b(?:наушник[а-я]*|гарнитур[а-я]*|headphones?|headsets?|earphones?|earbuds?)\b',
                         'laptop': r'\b(?:ноут\w*|laptop)\b'}.get(category, pattern)
            remainder = re.sub(removable, ' ', remainder)
            break
    c.brands = {b for b in BRANDS if re.search(rf'(?<![\w-]){re.escape(b)}(?![\w-])', q)}
    for brand in c.brands:
        remainder = remainder.replace(brand, ' ')
    for stem, name in USES.items():
        if stem in q:
            c.use_case = name
            remainder = re.sub(rf'\b{stem}\w*', ' ', remainder)
            break
    m = take(r'(\d+)\s*gb\s*(?:озу|ram|оперативн\w*(?:\s+памят\w*)?)')
    m = m or take(r'(?:озу|ram|оперативн\w*(?:\s+памят\w*)?)\s*(?:от\s+)?(\d+)\s*(?:gb\b)?')
    if not m and c.category == 'laptop' and not re.search(r'\bssd\b', q):
        m = take(r'(\d+)\s*gb\b')
    if m:
        c.min_ram_gb = int(m[1])
    if c.category in {'smartphone', 'tablet'}:
        pair = re.search(r'\b(\d+)\s*/\s*(\d+)\s*gb\b', remainder)
        if pair:
            c.min_ram_gb = int(pair[1])
            c.attributes['storage_gb'] = int(pair[2])
            remainder = remainder.replace(pair[0], ' ')
        else:
            capacity = re.search(r'(?:(от|не менее)\s+)?(\d+)\s*gb\b', remainder)
            if capacity:
                c.attributes['storage_gb'] = int(capacity[2])
                if capacity[1]:
                    c.minimum_attributes.add('storage_gb')
                remainder = remainder.replace(capacity[0], ' ')
    m = take(r'(?:ssd|накопител\w*|диск)\s*(?:от\s+)?(\d+)\s*gb\b')
    if not m and c.category == 'ssd':
        m = take(r'(\d+)\s*gb\b')
    if m:
        c.min_storage_gb = int(m[1])
        if c.category == 'ssd':
            c.attributes['capacity_gb'] = int(m[1])
            if 'от ' in m[0]:
                c.minimum_attributes.add('capacity_gb')
    for pattern, key, multiplier in [
        (r'(?:(от|не менее)\s+)?(\d+)\s*порт\w*', 'ports', 1),
        (r'(?:(от|не менее)\s+)?(\d+(?:[.,]\d+)?)\s*(?:гбит/с|gbps)', 'speed_mbps', 1000),
        (r'(?:(от|не менее)\s+)?(\d+(?:[.,]\d+)?)\s*(?:мбит/с|mbps)', 'speed_mbps', 1),
        (r'(?:(от|не менее)\s+)?(\d+(?:[.,]\d+)?)\s*(?:метр\w*|м\b)', 'length_m', 1),
        (r'(?:(от|не менее)\s+)?(\d+(?:[.,]\d+)?)\s*(?:вт|w)\b', 'power_w', 1),
    ]:
        m = take(pattern)
        if m:
            c.attributes[key] = number(m[2]) * multiplier
            if m[1]:
                c.minimum_attributes.add(key)
    m = take(r'\bcat\s*-?\s*(\d+[ae]?)\b')
    if m:
        c.attributes['cable_category'] = 'Cat' + m[1]
    if take(r'\busbc\b'):
        c.attributes['connector'] = 'USB-C'
    m = take(r'(\d+)\s*(?:шт\w*|штук\w*|единиц\w*)')
    if m:
        c.min_quantity = max(1, int(m[1]))
    m = take(r'(?:экран\w*|диагонал\w*)\s*(?:от\s*)?(\d+(?:[.,]\d+)?)')
    m = m or take(r'(\d+(?:[.,]\d+)?)\s*дюйм\w*')
    if m:
        c.min_screen_inches = number(m[1])
    m = take(r'(?:вес\w*\s*)?(?:до|не более)\s*(\d+(?:[.,]\d+)?)\s*кг')
    if m:
        c.max_weight_kg = number(m[1])
    for city in CITIES:
        if city in q:
            c.city = city
            remainder = re.sub(rf'\b{city}\w*', ' ', remainder)
            break
    if c.city is None:
        m = take(r'\b(?:в городе|город)\s+([а-я-]+)')
        if m:
            c.city = m[1]
    c.original_only = bool(re.search(r'\bоригинал\w*', q)) and not bool(re.search(r'не\s*оригинал', q))
    if re.search(r'\bнов(?:ый|ая|ые|ое)\b', q):
        c.condition = 'new'
    elif re.search(r'\bб/?у\b|\bused\b', q):
        c.condition = 'used'
    c.terms = list(dict.fromkeys(t for t in tokens(remainder) if t not in STOP and len(t) > 1))
    return c


def distance_km(lat1, lon1, lat2, lon2) -> float:
    a, b = math.radians(lat1), math.radians(lat2)
    dlat, dlon = b - a, math.radians(lon2 - lon1)
    h = math.sin(dlat / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(dlon / 2) ** 2
    return round(6371.0088 * 2 * math.asin(math.sqrt(min(1, max(0, h)))), 3)


def is_stale(offer: Offer, hours: int = 24) -> bool:
    try:
        dt = datetime.fromisoformat(offer.updated_at.replace('Z', '+00:00'))
        dt = dt.replace(tzinfo=dt.tzinfo or timezone.utc)
        return (datetime.now(timezone.utc) - dt).total_seconds() > hours * 3600
    except (ValueError, TypeError):
        return True


def _attribute_match(p: Product, key: str, value: Any, minimum: bool = False) -> bool:
    actual = p.specs.get(key)
    if key == 'ports' and actual is None:
        actual = p.specs.get('lan_ports')
    if actual is None and key in {'storage_gb', 'capacity_gb', 'ram_gb'}:
        actual = memory_specs(p.title, product_category(p.title) or p.category).get(key)
    if actual is None:
        return False
    if isinstance(value, (int, float)):
        try:
            return float(actual) >= value if minimum else float(actual) == value
        except (ValueError, TypeError):
            return False
    return normalize(actual) == normalize(value)


def product_matches(p: Product, c: SearchCriteria) -> bool:
    category = product_category(p.title) or p.category
    hand_tools = {'hammer', 'screwdriver', 'pliers', 'wrench'}
    if c.category and category != c.category and not (c.category == 'hand_tool' and category in hand_tools):
        return False
    if c.model_identifier and iphone_model(p.title) != c.model_identifier:
        return False
    if c.brands and p.brand.casefold() not in c.brands:
        return False
    # Descriptions and arbitrary specs often mention compatible or unrelated
    # goods. They cannot establish the identity of the requested item/model.
    # Explicit technical constraints are checked against specs below.
    doc = set(tokens(p.title))
    if any(term not in doc for term in c.terms):
        return False
    memory = memory_specs(p.title, category) if c.min_ram_gb is not None or c.min_storage_gb is not None else {}
    for value, actual in [(c.min_ram_gb, p.specs.get('ram_gb') or p.ram_gb or memory.get('ram_gb')),
                          (c.min_screen_inches, p.specs.get('screen_inches', p.screen_inches))]:
        if value is not None and (not actual or float(actual) < value):
            return False
    if c.min_storage_gb is not None:
        actual = (p.specs.get('capacity_gb') or memory.get('capacity_gb')) if category == 'ssd' else (p.specs.get('storage_gb') or p.storage_gb or memory.get('storage_gb'))
        if actual is None or float(actual) < c.min_storage_gb:
            return False
    if c.max_weight_kg is not None:
        actual = p.specs.get('weight_kg', p.weight_kg)
        if not actual or float(actual) > c.max_weight_kg:
            return False
    return all(_attribute_match(p, k, v, k in c.minimum_attributes) for k, v in c.attributes.items())


def rank_products(products: Iterable[Product], criteria: SearchCriteria, limit: int = 5,
                  sellers: Iterable[Seller] | None = None) -> list[SearchResult]:
    """Return individual eligible seller offers. Never silently relax a hard constraint."""
    c = criteria
    seller_map = {s.id: s for s in sellers or []}
    eligible = []
    for p in products:
        if not product_matches(p, c):
            continue
        for offer in p.offers:
            seller = seller_map.get(offer.seller_id)
            if offer.price <= 0 or offer.currency != 'RUB' or offer.availability in {'out_of_stock', 'removed', 'price_unverified', 'unverified'} or offer.quantity == 0:
                continue
            if not offer.is_demo and offer.source != 'demo' and is_stale(offer, hours=7 * 24):
                continue  # Failed checks must never keep an old price searchable indefinitely.
            if c.max_price is not None and offer.price > c.max_price:
                continue
            if c.min_price is not None and offer.price < c.min_price:
                continue
            if c.min_quantity and (offer.quantity is None or offer.quantity < c.min_quantity):
                continue
            if c.city and (not seller or normalize(c.city) not in normalize(seller.city)):
                continue
            if c.original_only and offer.originality not in {'seller_claim', 'verified'}:
                continue
            if c.condition and offer.condition != c.condition:
                continue
            distance = None
            if c.latitude is not None and c.longitude is not None and seller and seller.latitude is not None and seller.longitude is not None:
                distance = distance_km(c.latitude, c.longitude, seller.latitude, seller.longitude)
            if c.radius_km is not None and (distance is None or distance > c.radius_km):
                continue
            eligible.append((p, offer, seller, distance))
    if not eligible:
        return []
    lo, hi = min(o.price for _, o, _, _ in eligible), max(o.price for _, o, _, _ in eligible)
    scored = []
    for p, o, s, distance in eligible:
        reasons = ['Соответствует распознанным обязательным требованиям']
        price_score = 1 if lo == hi else (hi - o.price) / (hi - lo)
        proximity = 0 if distance is None else 1 / (1 + distance / 5)
        available = o.availability == 'in_stock' and o.last_check_status in {'', 'found'}
        fresh = not is_stale(o)
        score = 50 + 20 * price_score + 10 * available + 10 * proximity + 5 * fresh
        if c.use_case and c.use_case in p.use_cases:
            score += 5
            reasons.append('Подходит для: ' + c.use_case)
        if c.max_price is not None:
            reasons.append('В бюджете')
        if c.original_only:
            reasons.append('Оригинальность заявлена продавцом' if o.originality == 'seller_claim' else 'Оригинальность подтверждена источником')
        if distance is not None:
            reasons.append(f'{distance:.1f} км по прямой')
        if not available:
            reasons.append('Наличие не подтверждено')
        if o.last_check_status == 'missing':
            reasons.append('Страница товара не найдена; ожидается повторная проверка')
        elif o.last_check_status in {'error', 'unparsed', 'blocked', 'redirect'}:
            reasons.append('Последняя проверка не подтвердила цену; показана ранее сохранённая')
        if not fresh:
            reasons.append('Данные старше 24 ч или дата проверки неизвестна')
        scored.append(SearchResult(p, round(score, 1), reasons, o, s, distance, not fresh))
    if c.sort == 'price':
        scored.sort(key=lambda r: (r.offer.price, r.distance_km if r.distance_km is not None else math.inf, r.offer.id))
    elif c.sort == 'distance':
        scored.sort(key=lambda r: (r.distance_km if r.distance_km is not None else math.inf, r.offer.price, r.offer.id))
    else:
        scored.sort(key=lambda r: (-r.score, r.offer.price, r.offer.id))
    return scored[:limit]
