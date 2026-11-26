"""API демонстрационной страницы: поиск и подбор аналогов.

Модели и каталог загружаются при первом запросе (ленивая инициализация), чтобы
не замедлять запуск сервера разметки, который использует тот же модуль.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from .analogs import (COMPATIBLE, DEFAULT_GROUP_WEIGHTS, NEEDS_CHECK, OK, Item, Verdict, _show,
                      best_offer, find_analogs, original_gaps)
from .db import connect, load_items
from .dictionary import BRAND_TIERS, attribute, category

router = APIRouter()


def warmup() -> None:
    """Запускается при старте демо-сервера (переменная SF_DEMO_WARMUP=1)."""
    with _lock:
        _init()
_lock = threading.Lock()
_state: dict[str, Any] = {}

STOCK_RU = {"in_stock": "в наличии", "low": "мало", "on_order": "под заказ",
            "out_of_stock": "нет в наличии", "unknown": "наличие не указано"}
TIER_RU = {t.code: t.label_ru.split(" (")[0] for t in BRAND_TIERS}
GROUPS_RU = {"price": "Цена", "tech": "Характеристики", "brand_tier": "Уровень производителя",
             "warranty": "Гарантия", "lead_time": "Срок поставки"}


def _init() -> dict[str, Any]:
    if not _state:
        import os
        import torch
        # все ядра машины мешают друг другу (замер: 8 потоков — 164 мс на запрос, 4 — 32 мс)
        torch.set_num_threads(int(os.environ.get("SF_TORCH_THREADS", min(4, os.cpu_count() or 4))))
        from .search import SearchEngine
        conn = connect(os.environ.get("SF_DB", "searchfast"))
        dense = os.environ.get("SF_DENSE", "1") != "0"       # SF_DENSE=0 — без нейросети (тесты, очень слабые машины)
        engine = SearchEngine(conn, reranker_name=None, dense=dense)   # cross-encoder на CPU медленный — выключен
        t = time.perf_counter()
        info = engine.build()
        if dense:
            engine.search("прогрев модели", "hybrid", k=1)    # загрузить нейросеть заранее, а не на первом запросе
        conn.rollback()
        items, mpns = load_items(conn)
        from .app_store import ensure_schema
        ensure_schema(conn)
        _state.update(conn=conn, engine=engine, items={int(i.id[1:]): i for i in items}, mpns=mpns,
                      build_info=info, built_at=datetime.now(timezone.utc), build_ms=(time.perf_counter() - t) * 1000,
                      data_at=_data_at(conn))
    return _state


def _data_at(conn):
    r = conn.execute("SELECT max(finished_at) FROM import_batch").fetchone()[0]
    conn.rollback()
    return r


def reload_if_changed() -> bool:
    """После синхронизации прайсов пересобирает индекс и каталог в памяти (без перезапуска сервера)."""
    with _lock:
        st = _init()
        conn = st["conn"]
        new = _data_at(conn)
        if new is None or new == st.get("data_at"):
            return False
        t = time.perf_counter()
        info = st["engine"].build()
        items, mpns = load_items(conn)
        conn.rollback()
        st.update(items={int(i.id[1:]): i for i in items}, mpns=mpns, build_info=info,
                  built_at=datetime.now(timezone.utc), build_ms=(time.perf_counter() - t) * 1000, data_at=new)
        return True


def _specs(it: Item, limit: int | None = None) -> list[dict]:
    out = []
    for ca in category(it.category).attributes:
        v = it.attrs.get(ca.attribute)
        if v is None:
            continue
        out.append({"name": attribute(ca.attribute).name_ru, "value": _show(ca.attribute, v), "critical": ca.critical})
    return out[:limit] if limit else out


def _offer(o) -> dict | None:
    if o is None:
        return None
    return {"supplier": o.supplier, "price": o.price, "stock": STOCK_RU.get(o.stock_status, o.stock_status),
            "checked_at": o.checked_at.isoformat() if o.checked_at else None, "url": o.url,
            "warranty_months": o.warranty_months, "lead_time_days": o.lead_time_days}


def _card(pid: int, it: Item) -> dict:
    # один товар может лежать у поставщика по нескольким адресам — показываем одно предложение на поставщика
    offers, seen = [], set()
    for o in sorted(it.offers, key=lambda o: (o.price, o.checked_at is None)):
        if o.supplier not in seen:
            seen.add(o.supplier)
            offers.append(o)
    return {"id": pid, "title": it.title, "brand": it.brand, "category": it.category,
            "category_ru": category(it.category).name_ru,
            "tier": TIER_RU.get(it.brand_tier or "", None),
            "best": _offer(best_offer(it)), "offers": [_offer(o) for o in offers], "specs": _specs(it, 6)}


@router.get("/api/status")
def status():
    with _lock:
        st = _init()
        conn = st["conn"]
        sup = conn.execute(
            """SELECT s.name, max(b.finished_at), count(DISTINCT o.id) FILTER (WHERE o.is_active)
               FROM supplier s LEFT JOIN import_batch b ON b.supplier_id = s.id AND b.status IN ('done','skipped')
               LEFT JOIN supplier_item si ON si.supplier_id = s.id LEFT JOIN offer o ON o.supplier_item_id = si.id
               GROUP BY s.name ORDER BY s.name""").fetchall()
        conn.rollback()
        cats: dict[str, int] = {}
        for it in st["items"].values():
            cats[category(it.category).name_ru] = cats.get(category(it.category).name_ru, 0) + 1
        return {"products": len(st["items"]), "categories": cats,
                "suppliers": [{"name": n, "synced_at": t.isoformat() if t else None, "offers": c} for n, t, c in sup],
                "index_built_ms": round(st["build_ms"]), "model": st["engine"].model_name,
                "index_built_at": st["built_at"].isoformat(),
                "data_synced_at": st["data_at"].isoformat() if st.get("data_at") else None}


@router.get("/api/search")
def search(q: str = Query(min_length=1, max_length=200), mode: str = "hybrid", k: int = Query(10, ge=1, le=50)):
    if mode not in ("bm25", "dense", "hybrid"):
        raise HTTPException(400, "mode: bm25 | dense | hybrid")
    with _lock:
        st = _init()
        r = st["engine"].search(q, mode, k=k)
        st["conn"].rollback()
        cons = [{"name": attribute(c).name_ru, "value": _show(c, v)} for c, v in r.constraints.items()]
        hits = []
        for h in r.hits:
            it = st["items"].get(h.product_id)
            if it is None:
                continue
            card = _card(h.product_id, it)
            card.update(exact_sku=h.exact_sku, ranks=h.ranks)
            hits.append(card)
        return {"query": q, "mode": mode, "timings_ms": {k: round(v, 1) for k, v in r.timings_ms.items()},
                "understood": {"category": r.category, "category_ru": category(r.category).name_ru if r.category else None,
                               "constraints": cons, "expansions": r.expansions,
                               "exact_sku": any(h["exact_sku"] for h in hits),
                               "out_of_domain": r.out_of_domain},
                "hits": hits}


def _verdict(v: Verdict, names: dict[str, str]) -> dict:
    return {**_card(int(v.item.id[1:]), v.item), "status": v.status, "rank": v.rank,
            "closeness": round(v.closeness, 4) if v.closeness is not None else None,
            "offer": _offer(v.offer),
            "problems": [c.message for c in v.problems if c.status != OK],
            "warnings": [c.message for c in v.warnings],
            "passed": [c.message for c in v.checks if c.critical and c.status == OK],
            "imputed": [GROUPS_RU.get(c) or attribute(c).name_ru for c in v.imputed],
            "dominated_by": [names.get(d, d) for d in v.dominated_by]}


@router.get("/api/analogs/{pid}")
def analogs(pid: int, price: float = DEFAULT_GROUP_WEIGHTS["price"], tech: float = DEFAULT_GROUP_WEIGHTS["tech"],
            brand_tier: float = DEFAULT_GROUP_WEIGHTS["brand_tier"], warranty: float = DEFAULT_GROUP_WEIGHTS["warranty"],
            lead_time: float = DEFAULT_GROUP_WEIGHTS["lead_time"], fresh_days: int = Query(7, ge=1, le=60)):
    weights = {"price": price, "tech": tech, "brand_tier": brand_tier, "warranty": warranty, "lead_time": lead_time}
    if sum(weights.values()) <= 0 or min(weights.values()) < 0:
        raise HTTPException(400, "веса должны быть неотрицательными и не все нулевые")
    with _lock:
        st = _init()
        orig = st["items"].get(pid)
        if orig is None:
            raise HTTPException(404, "товар не найден")
        t = time.perf_counter()
        cands = [it for it in st["items"].values() if it.category == orig.category]
        ranking, incompatible = find_analogs(orig, cands, weights, include_incompatible=True, fresh_days=fresh_days)
        ms = (time.perf_counter() - t) * 1000
    names = {it.id: f"{it.brand or ''} {it.title}".strip() for it in st["items"].values()}
    total_w = sum(weights.values())
    return {
        "original": {**_card(pid, orig), "specs": _specs(orig),
                     "gaps": [attribute(g).name_ru for g in original_gaps(orig)]},
        "weights": {GROUPS_RU[k]: round(v / total_w, 3) for k, v in weights.items()},
        "criteria": [{"code": c.code, "name": GROUPS_RU.get(c.code) or attribute(c.code).name_ru,
                      "kind": c.kind, "weight": round(c.weight / total_w, 3)} for c in ranking.criteria],
        "compatible": [_verdict(v, names) for v in ranking.verdicts if v.status == COMPATIBLE],
        "needs_check": [_verdict(v, names) for v in ranking.verdicts if v.status == NEEDS_CHECK],
        "no_offer": [_card(int(v.item.id[1:]), v.item) | {"status": v.status} for v in ranking.excluded_no_offer],
        "incompatible": [{"id": int(v.item.id[1:]), "title": v.item.title, "brand": v.item.brand,
                          "reasons": [c.message for c in v.problems if c.status != OK]} for v in incompatible],
        "fresh_days": fresh_days, "took_ms": round(ms, 1),
    }
