"""Shared normalization for queries and the full-text index (no external AI required)."""
import re


def source_identity(value: str) -> str:
    """Frozen original key format: search aliases must not change persisted IDs."""
    value = str(value).casefold().replace('ё', 'е').replace('\xa0', ' ')
    value = re.sub(r'\b(?:usb|type|тайп|тип)\s*[-–]?\s*[cс]\b', 'usbc', value)
    value = re.sub(r'\bэппл\b|\bэпл\b', 'apple', value)
    value = re.sub(r'\bайфон[а-я]*\b', 'iphone', value)
    value = re.sub(r'(\d+(?:[.,]\d+)?)\s*(?:тб|tb)\b', lambda m: str(int(float(m[1].replace(',', '.')) * 1000)) + ' gb', value)
    return re.sub(r'\bгб\b', 'gb', value)


def normalize(value: str) -> str:
    value = str(value).casefold().replace("ё", "е").replace("\xa0", " ")
    value = re.sub(r"\b(?:usb|type|тайп|тип)\s*[-–]?\s*[cс]\b", "usbc", value)
    value = re.sub(r"\bэппл\b|\bэпл\b", "apple", value)
    value = re.sub(r"\bайфон[а-я]*(?=\d|\b)", "iphone", value)
    value = re.sub(r"\b(iphone|ipad)\s*(?=\d)", r"\1 ", value)
    if re.search(r'\b(?:iphone|ipad|macbook|galaxy|redmi|poco)\b', value):
        value = re.sub(r'(\d)(?=pro(?:max)?\b|про(?:макс)?\b)', r'\1 ', value)
        value = re.sub(r'\b(?:промакс|про[\s-]+макс|pro[\s-]*max)\b', 'pro max', value)
        for alias, canonical in [('про', 'pro'), ('макс', 'max'), ('плюс', 'plus'), ('мини', 'mini')]:
            value = re.sub(rf'\b{alias}\b', canonical, value)
    value = re.sub(r"(\d+(?:[.,]\d+)?)\s*(?:тб|tb|терабайт(?:а|ов)?)\b", lambda m: str(int(float(m[1].replace(',', '.')) * 1000)) + ' gb', value)
    value = re.sub(r"(?<=\d)\s*(?:гб|gb|гигабайт(?:а|ов)?)\b", " gb", value)
    value = re.sub(r"\bгб\b", "gb", value)
    return value


def iphone_model(value: str) -> str | None:
    match = re.search(r'\biphone\s+(\d{1,2}[a-z]?)(?:\s+(pro\s+max|pro|plus|mini|air))?\b', normalize(value))
    return 'iphone ' + match[1] + (' ' + match[2] if match[2] else '') if match else None


def memory_specs(title: str, category: str | None) -> dict:
    """Read memory from the product title, never from compatibility/marketing text."""
    q = normalize(title)
    result = {}
    ram = re.search(r'(\d+)\s*gb\s*(?:озу|ram|оперативн\w*)|(?:озу|ram|оперативн\w*(?:\s+памят\w*)?)\s*(\d+)\s*gb', q)
    if ram:
        result['ram_gb'] = int(ram[1] or ram[2])
    if category in {'smartphone', 'tablet'}:
        pair = re.search(r'\b(\d+)\s*/\s*(\d+)\s*gb\b', q)
        if pair:
            result.update(ram_gb=int(pair[1]), storage_gb=int(pair[2]))
        else:
            # Exclude explicit RAM values before reading storage capacity.
            remaining = q[:ram.start()] + q[ram.end():] if ram else q
            capacities = {int(n) for n in re.findall(r'(\d+)\s*gb\b', remaining)}
            if len(capacities) == 1:
                result['storage_gb'] = capacities.pop()
    elif category == 'ssd':
        match = re.search(r'(\d+)\s*gb\b', q)
        if match:
            result['capacity_gb'] = int(match[1])
    return result


def tokens(value: str) -> list[str]:
    result = []
    for token in re.findall(r"[a-zа-я0-9]+", normalize(value)):
        # A deliberately small Russian suffix normalizer, identical at ingest/search.
        if len(token) > 5 and re.fullmatch(r"[а-я]+", token):
            token = re.sub(r"(?:ами|ями|ого|ему|ыми|ими|ов|ев|ой|ая|ый|ий|ые|ие|ом|ам|ям|ах|ях|а|я|ы|и|у|е)$", "", token)
        result.append(token)
    return result


def document(product) -> str:
    return " ".join(tokens(" ".join([
        product.title, product.category, product.description,
        *[str(value) for value in product.specs.values()],
    ])))
