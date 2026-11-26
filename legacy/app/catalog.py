import json
from pathlib import Path

from .models import Offer, Product, Seller


class CatalogRepository:
    """Единый источник нормализованных товаров, продавцов и предложений."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._products: list[Product] | None = None
        self._sellers: dict[str, Seller] = {}
        self._offers: list[Offer] = []

    def _load(self) -> None:
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self._sellers = {item["id"]: Seller(**item) for item in raw.get("sellers", [])}
        self._offers = [Offer(**item) for item in raw.get("offers", [])]
        self._products = [Product.from_dict(item) for item in raw.get("products", [])]
        if not self._sellers:
            self._sellers["demo-store"] = Seller("demo-store", "Demo Store", "Симферополь")
        for product in self._products:
            product_offers = [offer for offer in self._offers if offer.product_id == product.id] or list(product.offers)
            if not product_offers and product.price:
                product_offers = [Offer(f"offer-{product.id}", product.id, "demo-store", product.price, 1, "in_stock")]
            product.offers = product_offers

    def all(self) -> list[Product]:
        if self._products is None:
            self._load()
        return list(self._products or [])

    def sellers(self) -> list[Seller]:
        if self._products is None:
            self._load()
        return list(self._sellers.values())

    def offers(self) -> list[Offer]:
        if self._products is None:
            self._load()
        return list(self._offers)

    def find(self, text: str) -> list[Product]:
        normalized = " ".join(text.lower().split())
        return [p for p in self.all() if normalized in p.title.lower() or normalized == p.id]
