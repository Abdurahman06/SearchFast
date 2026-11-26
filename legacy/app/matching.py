import re
from difflib import SequenceMatcher

from .models import Product


def normalize_text(value: str) -> str:
    value = value.lower().replace("ё", "е")
    value = re.sub(r"[^\w\s]", " ", value)
    return " ".join(value.split())


def product_identity_score(left: Product, right: Product) -> float:
    """Оценивает вероятность, что два предложения относятся к одному товару."""
    if left.brand.lower() != right.brand.lower() or left.category != right.category:
        return 0.0
    model_score = SequenceMatcher(None, normalize_text(left.model), normalize_text(right.model)).ratio()
    shared_specs = 0
    comparable_specs = 0
    for key in set(left.specs) | set(right.specs):
        if key in left.specs and key in right.specs:
            comparable_specs += 1
            shared_specs += int(str(left.specs[key]).lower() == str(right.specs[key]).lower())
    spec_score = shared_specs / comparable_specs if comparable_specs else 0.5
    return round(0.7 * model_score + 0.3 * spec_score, 3)


def group_similar_products(products: list[Product], threshold: float = 0.9) -> list[list[Product]]:
    groups: list[list[Product]] = []
    for product in products:
        for group in groups:
            if product_identity_score(product, group[0]) >= threshold:
                group.append(product)
                break
        else:
            groups.append([product])
    return groups
