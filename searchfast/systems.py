"""Сравниваемые поисковые системы для экспериментов главы 3.

    legacy_rules   — поиск прототипа (правила + жёсткие фильтры), «обычный поиск»
    bm25_plain     — BM25 без словаря понятий и без канала ТТХ
    bm25           — BM25 + словарь понятий
    dense          — векторный поиск (e5-small)
    hybrid_text    — RRF(bm25, dense) без канала ТТХ
    hybrid         — RRF(bm25, dense, ТТХ)
    hybrid_rerank  — hybrid + cross-encoder
Каждая система возвращает ранжированный список устойчивых ключей товаров.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

from .evaluation import product_keys
from .search import DEFAULT_RERANKER, SearchEngine

ROOT = Path(__file__).resolve().parent.parent
LEGACY = ROOT / "legacy"

SYSTEMS = ("legacy_rules", "bm25_plain", "bm25", "dense", "hybrid_text", "hybrid", "hybrid_rerank")


class Runner:
    def __init__(self, conn, legacy_db: Path | None = LEGACY / "data" / "network.sqlite3", rerank: bool = True):
        self.conn = conn
        self.engine = SearchEngine(conn, reranker_name=DEFAULT_RERANKER if rerank else None)
        self.build_info = self.engine.build()
        self.keys = product_keys(conn)
        # артикул поставщика → ключ товара (для сопоставления выдачи прототипа)
        self.sku_key = {sku: self.keys[pid] for sku, pid in conn.execute(
            "SELECT supplier_sku, product_id FROM supplier_item WHERE product_id IS NOT NULL").fetchall()}
        self.legacy = None
        if legacy_db is not None and legacy_db.exists():
            if str(LEGACY) not in sys.path:
                sys.path.insert(0, str(LEGACY))
            from app.index import IndexRepository          # noqa: E402  (код прототипа)
            from app.search import parse_query, rank_products
            products, sellers = IndexRepository(legacy_db, include_demo=False).snapshot()
            self.legacy = (products, sellers, parse_query, rank_products)

    def available(self) -> list[str]:
        out = [s for s in SYSTEMS if s != "legacy_rules" or self.legacy]
        if self.engine.reranker_name is None:
            out.remove("hybrid_rerank")
        return out

    def run(self, system: str, query: str, k: int = 20) -> tuple[list[str], float]:
        """(ключи товаров по убыванию релевантности, время в мс)."""
        t = time.perf_counter()
        if system == "legacy_rules":
            products, sellers, parse_query, rank_products = self.legacy
            res = rank_products(products, parse_query(query), limit=k * 3, sellers=sellers)
            keys: list[str] = []
            for r in res:
                key = self.sku_key.get(r.offer.id) if r.offer else None
                if key and key not in keys:
                    keys.append(key)
            return keys[:k], (time.perf_counter() - t) * 1000
        mode, kw = {
            "bm25_plain": ("bm25", {"expand": False, "structured": False, "sku_boost": False}),
            "bm25": ("bm25", {}),
            "dense": ("dense", {}),
            "hybrid_text": ("hybrid", {"structured": False}),
            "hybrid": ("hybrid", {}),
            "hybrid_rerank": ("hybrid_rerank", {}),
        }[system]
        r = self.engine.search(query, mode, k=k, **kw)
        return [self.keys[h.product_id] for h in r.hits if h.product_id in self.keys], r.timings_ms["total"]
