import asyncio
from pathlib import Path

from ..catalog import CatalogRepository
from ..models import Product, Seller
from ..search import SearchCriteria
from .base import SourceResult


class CatalogConnector:
    """Локальный индекс. В продакшене аналогичный контракт реализуют Yandex Maps, сайты и Avito."""

    name = "local-index"

    def __init__(self, path: str | Path):
        self.catalog = CatalogRepository(path)

    async def search(self, query: str, criteria: SearchCriteria) -> SourceResult:
        products = await asyncio.to_thread(self.catalog.all)
        sellers = await asyncio.to_thread(self.catalog.sellers)
        return SourceResult(
            source=self.name,
            products=products,
            sellers=sellers,
            scanned_pages=1,
            total_candidates=len(products),
        )
