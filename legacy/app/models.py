from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(slots=True)
class Seller:
    id: str
    name: str
    city: str
    address: str = ""
    website: str = ""
    latitude: float | None = None
    longitude: float | None = None


@dataclass(slots=True)
class Offer:
    id: str
    product_id: str
    seller_id: str
    price: float
    quantity: int | None = None
    availability: str = "unknown"
    url: str = ""
    updated_at: str = ""
    source: str = "demo"
    currency: str = "RUB"
    condition: str = "unknown"
    originality: str = "unknown"
    is_demo: bool = False
    last_checked_at: str = ""
    last_check_status: str = ""
    missing_count: int = 0
    last_missing_at: str = ""


@dataclass(slots=True)
class Product:
    """Нормализованный товар, общий для всех категорий техники."""

    id: str
    brand: str
    model: str
    category: str = "other"
    price: int = 0
    description: str = ""
    specs: dict[str, Any] = field(default_factory=dict)
    offers: list[Offer] = field(default_factory=list)
    use_cases: list[str] = field(default_factory=list)
    # Эти поля оставлены для совместимости с ноутбучным демо-каталогом.
    cpu: str = ""
    ram_gb: int = 0
    storage_gb: int = 0
    gpu: str = ""
    screen_inches: float = 0.0
    weight_kg: float = 0.0
    battery_hours: int = 0

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "Product":
        values = dict(raw)
        raw_offers = values.pop("offers", [])
        values.setdefault("specs", {})
        product = cls(**values)
        product.offers = [Offer(**offer) if isinstance(offer, dict) else offer for offer in raw_offers]
        product._sync_legacy_specs()
        return product

    def _sync_legacy_specs(self) -> None:
        self.specs = dict(self.specs)
        legacy = {
            "cpu": self.cpu, "ram_gb": self.ram_gb, "storage_gb": self.storage_gb,
            "gpu": self.gpu, "screen_inches": self.screen_inches,
            "weight_kg": self.weight_kg, "battery_hours": self.battery_hours,
        }
        for key, value in legacy.items():
            if value not in (None, "", 0, 0.0):
                self.specs.setdefault(key, value)
        for key in legacy:
            if key in self.specs and getattr(self, key) in (None, "", 0, 0.0):
                setattr(self, key, self.specs[key])

    @property
    def title(self) -> str:
        if self.model.casefold().startswith(self.brand.casefold()):
            return self.model
        return f"{self.brand} {self.model}".strip()

    @property
    def best_price(self) -> float:
        prices = [offer.price for offer in self.offers if offer.price > 0]
        return min(prices) if prices else self.price

    @property
    def total_quantity(self) -> int:
        return sum(max(0, offer.quantity or 0) for offer in self.offers)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "brand": self.brand, "model": self.model,
            "category": self.category, "price": self.price, "description": self.description,
            "specs": self.specs, "use_cases": self.use_cases,
            "offers": [asdict(offer) for offer in self.offers],
        }
