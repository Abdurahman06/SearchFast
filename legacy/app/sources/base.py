from dataclasses import dataclass, field
from typing import Protocol

from ..models import Offer, Product, Seller
from ..search import SearchCriteria


@dataclass(slots=True)
class PageObservation:
    url: str
    status: str  # found, missing (404), gone (410), error, unparsed, blocked


@dataclass(slots=True)
class SourceResult:
    source: str
    products: list[Product] = field(default_factory=list)
    sellers: list[Seller] = field(default_factory=list)
    scanned_pages: int = 0
    total_candidates: int = 0
    warnings: list[str] = field(default_factory=list)
    observations: list[PageObservation] = field(default_factory=list)


class SourceConnector(Protocol):
    name: str

    async def search(self, query: str, criteria: SearchCriteria) -> SourceResult:
        """Ищет по всему доступному индексу источника и возвращает нормализованные данные."""


@dataclass(slots=True)
class SourceHealth:
    name: str
    ok: bool
    elapsed_ms: int
    error: str = ""
    scanned_pages: int = 0
    total_candidates: int = 0
