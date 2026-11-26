"""Публичный слой ранжирования для API и будущего Mini App."""

from collections.abc import Iterable

from .models import Product
from .search import SearchCriteria, SearchResult, rank_products


def rank_offers(products: Iterable[Product], criteria: SearchCriteria, sellers=None, limit: int = 20) -> list[SearchResult]:
    return rank_products(products, criteria, limit=limit, sellers=sellers)
