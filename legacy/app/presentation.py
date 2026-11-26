from .models import Offer, Product, Seller
from html import escape


def format_price(value: int) -> str:
    return f"{value:,}".replace(",", " ") + " ₽"


def format_product(product: Product, score: float | None = None, reasons: list[str] | None = None,
                   offer: Offer | None = None, seller: Seller | None = None,
                   distance_km: float | None = None, stale: bool = False) -> str:
    score_line = f"\n🎯 Соответствие запросу: {score:.0f}/100" if score is not None else ""
    why = f"\n💡 {escape(', '.join(reasons))}" if reasons else ""
    specs = product.specs.copy()
    highlights = []
    for key, label in (("ports", "портов"), ("speed_mbps", "Мбит/с"), ("capacity_gb", "ГБ"), ("length_m", "м"), ("wifi_standard", "Wi-Fi")):
        if key in specs:
            highlights.append(f"{label}: {specs[key]}")
    if product.category == "laptop":
        highlights = [f"{product.cpu}, {product.ram_gb} ГБ ОЗУ, SSD {product.storage_gb} ГБ", f"{product.screen_inches}\" · {product.gpu}"]
    selected = f"\n🏪 {escape(seller.name) if seller else 'Продавец'} · {format_price(offer.price)}" if offer else ""
    if seller:
        selected += f" · {escape(seller.city)} · {escape(seller.address)}"
    if distance_km is not None:
        selected += f" · {distance_km:.1f} км по прямой"
    offer_line = f"\nПредложений в индексе: {len(product.offers)}"
    if offer:
        offer_line += f"\nПроверено: {escape(offer.updated_at) if offer.updated_at else 'дата неизвестна'}"
        if offer.is_demo:
            offer_line += '\n🧪 Демонстрационный товар — цена вымышленная'
    freshness = "\n⚠️ Данные требуют обновления" if stale else ""
    return (
        f"🛍 <b>{escape(product.title)}</b>\n"
        f"🏷 Категория: {escape(product.category)}\n"
        f"💰 от {format_price(int(offer.price if offer else product.best_price))}{selected}\n"
        f"⚙️ {escape(' · '.join(highlights) if highlights else product.description)}"
        f"{offer_line}\n{escape(product.description)}{freshness}{score_line}{why}"
    )


def format_comparison(products: list[Product]) -> str:
    lines = ["⚖️ <b>Сравнение товаров</b>"]
    for product in products:
        specs = ", ".join(f"{key}={value}" for key, value in product.specs.items() if value not in (None, "", 0))
        lines.append(
            f"\n<b>{escape(product.title)}</b> ({escape(product.category)})\n"
            f"Цена: от {format_price(product.best_price)}\n"
            f"Характеристики: {escape(specs) or 'не указаны'}\n"
            f"Предложений: {len(product.offers)}"
            + ('\n🧪 Содержит демонстрационные предложения' if any(o.is_demo for o in product.offers) else '')
        )
    return "\n".join(lines)
