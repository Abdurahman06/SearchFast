import asyncio
import time
from dataclasses import dataclass, field

from ..matching import normalize_text
from ..normalization import normalize
from ..models import Product, Seller
from ..search import SearchCriteria, SearchResult, rank_products
from .base import SourceConnector, SourceHealth, SourceResult


@dataclass(slots=True)
class AggregatedSearch:
    results: list[SearchResult]
    sources: list[SourceHealth]
    cached: bool = False
    warnings: list[str] = field(default_factory=list)
    elapsed_ms: int = 0


class SearchCoordinator:
    """Параллельный поиск по индексам с кэшем и объединением дублей."""

    def __init__(self, connectors: list[SourceConnector], cache_ttl_seconds: int = 300, timeout_seconds: float = 8.0):
        self.connectors = connectors
        self.cache_ttl_seconds = cache_ttl_seconds
        self.timeout_seconds = timeout_seconds
        self._cache: dict[str, tuple[float, AggregatedSearch]] = {}

    async def search(self, query: str, criteria: SearchCriteria, limit: int = 20) -> AggregatedSearch:
        started = time.perf_counter()
        key = f"{query.strip().lower()}::{limit}::{criteria.latitude}:{criteria.longitude}:{criteria.radius_km}:{criteria.sort}"
        cached = self._cache.get(key)
        if cached and time.time() - cached[0] < self.cache_ttl_seconds:
            response = cached[1]
            return AggregatedSearch(response.results, response.sources, True, response.warnings, response.elapsed_ms)

        async def run(connector: SourceConnector) -> tuple[SourceResult | None, SourceHealth]:
            timer = time.perf_counter()
            try:
                result = await asyncio.wait_for(connector.search(query, criteria), self.timeout_seconds)
                health = SourceHealth(connector.name, True, int((time.perf_counter() - timer) * 1000),
                                      scanned_pages=result.scanned_pages, total_candidates=result.total_candidates)
                return result, health
            except Exception as exc:  # один недоступный источник не блокирует выдачу
                health = SourceHealth(connector.name, False, int((time.perf_counter() - timer) * 1000), str(exc))
                return None, health

        completed = await asyncio.gather(*(run(connector) for connector in self.connectors))
        products: list[Product] = []
        sellers: dict[str, Seller] = {}
        sources: list[SourceHealth] = []
        warnings: list[str] = []
        for result, health in completed:
            sources.append(health)
            if not result:
                warnings.append(f"Источник {health.name} временно недоступен")
                continue
            products.extend(result.products)
            sellers.update({seller.id: seller for seller in result.sellers})
            warnings.extend(result.warnings)

        products = self._merge_duplicates(products)
        ranked = rank_products(products, criteria, limit=limit, sellers=sellers.values())
        response = AggregatedSearch(
            ranked,
            sources,
            False,
            warnings,
            int((time.perf_counter() - started) * 1000),
        )
        self._cache[key] = (time.time(), response)
        return response

    @staticmethod
    def _merge_duplicates(products: list[Product]) -> list[Product]:
        # Exact normalized model buckets avoid quadratic fuzzy comparisons and
        # accidental merging of similar but different capacities/generations.
        merged: list[Product] = []
        by_id = {}
        buckets = {}
        for product in products:
            key = (normalize_text(product.brand), product.category, normalize_text(normalize(product.model)))
            existing = by_id.get(product.id)
            if existing is None and product.brand:
                existing = next((item for item in buckets.get(key, [])
                                 if all(str(item.specs[k]).casefold() == str(product.specs[k]).casefold()
                                        for k in item.specs.keys() & product.specs.keys())), None)
            if existing is None:
                merged.append(product)
                buckets.setdefault(key, []).append(product)
                by_id[product.id] = product
                continue
            by_id[product.id] = existing
            known_offers = {offer.id for offer in existing.offers}
            existing.offers.extend(offer for offer in product.offers if offer.id not in known_offers)
        return merged
