from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import Response

from .config import get_settings
from .index import initialize_index
from .database import Database
from .links import avito_search_url
from .search import parse_query
from .sources.coordinator import SearchCoordinator
from .sources.index import IndexConnector
from .sources.registry import discovery_status
from .kits import KitRequest, KitText, build_kit, estimate_text, parse_kit_text


DEFAULT_CATALOG = Path(__file__).resolve().parent.parent / "data" / "catalog.json"


def create_app(catalog_path: str | Path = DEFAULT_CATALOG, connectors=None, settings=None) -> FastAPI:
    settings = settings or get_settings()
    catalog = initialize_index(settings, catalog_path)
    configured = connectors if connectors is not None else [IndexConnector(catalog)]
    coordinator = SearchCoordinator(configured, cache_ttl_seconds=0)
    api = FastAPI(title="App Technical Search API", version="0.2.0")
    @api.middleware('http')
    async def fresh_local_app(request, call_next):
        response = await call_next(request)
        if request.url.path in {'/', '/index.html', '/kit.html', '/kit.js'} or request.url.path.startswith('/api/'):
            response.headers['Cache-Control'] = 'no-store'
        return response
    api.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

    @api.get("/api/health")
    def health() -> dict:
        return {"status": "ok", "mode": "free", "demo_mode": settings.demo_mode,
                "products": len(catalog.all()), "sellers": len(catalog.sellers())}

    @api.post('/api/kit/parse')
    def kit_parse(request: KitText) -> dict:
        return parse_kit_text(request.text)

    @api.post('/api/kit')
    def kit(request: KitRequest) -> dict:
        products, sellers = catalog.snapshot()
        result = build_kit(request, products, sellers)
        result['estimate'] = estimate_text(result)
        return result

    @api.post('/api/kit/export')
    def kit_export(request: KitRequest) -> Response:
        products, sellers = catalog.snapshot()
        result = build_kit(request, products, sellers)
        return Response(estimate_text(result), media_type='text/plain; charset=utf-8',
                        headers={'Content-Disposition': 'attachment; filename="searchfast-estimate.txt"'})

    @api.get('/api/catalog-summary')
    def catalog_summary() -> dict:
        products, sellers = catalog.snapshot()
        rows = {seller.id: {'id': seller.id, 'name': seller.name, 'address': seller.address,
                            'city': seller.city, 'products': 0} for seller in sellers}
        for product in products:
            for seller_id in {o.seller_id for o in product.offers}:
                if seller_id in rows:
                    rows[seller_id]['products'] += 1
        return {'products': len(products), 'stores': sorted(rows.values(), key=lambda row: -row['products'])}

    @api.get('/api/sources')
    def sources() -> list[dict]:
        return catalog.status()

    @api.get('/api/catalog-maintenance')
    def catalog_maintenance() -> dict:
        database = Database(settings.database_path)
        try:
            summary = database.lifecycle_summary()
            summary['discovery'] = discovery_status(settings)
            return summary
        finally:
            database.close()

    @api.get("/api/categories")
    def categories() -> list[str]:
        return sorted({product.category for product in catalog.all()})

    @api.get("/api/search")
    async def search(q: str = Query(..., min_length=1), limit: int = Query(10, ge=1, le=50),
                     lat: float | None = Query(None, ge=-90, le=90), lon: float | None = Query(None, ge=-180, le=180),
                     radius_km: float | None = Query(None, gt=0), sort: str = Query('relevance', pattern='^(relevance|price|distance)$')) -> dict:
        if (lat is None) != (lon is None) or ((radius_km is not None or sort == 'distance') and lat is None):
            raise HTTPException(422, 'Передайте обе координаты для поиска по расстоянию')
        parsed = parse_query(q)
        parsed.latitude, parsed.longitude, parsed.radius_km, parsed.sort = lat, lon, radius_km, sort
        criteria = asdict(parsed)
        criteria['brands'] = sorted(parsed.brands)
        criteria['minimum_attributes'] = sorted(parsed.minimum_attributes)
        response = await coordinator.search(q, parsed, limit)
        return {
            "query": q,
            "criteria": criteria,
            "cached": response.cached,
            "elapsed_ms": response.elapsed_ms,
            "sources": [{"name": item.name, "ok": item.ok, "elapsed_ms": item.elapsed_ms,
                         "scanned_pages": item.scanned_pages, "total_candidates": item.total_candidates,
                         "error": item.error} for item in response.sources],
            "warnings": response.warnings,
            "avito_url": avito_search_url(q),
            "source_updates": catalog.status(),
            "results": [
                {"score": item.score, "reasons": item.reasons, "distance_km": item.distance_km,
                 "stale": item.stale,
                 "offer": asdict(item.offer) if item.offer else None,
                 "seller": asdict(item.seller) if item.seller else None,
                 "product": item.product.as_dict()}
                for item in response.results
            ],
        }

    @api.get("/api/products/{product_id}")
    def product(product_id: str) -> dict:
        found = [item for item in catalog.all() if item.id == product_id]
        if not found:
            raise HTTPException(status_code=404, detail="Товар не найден")
        return found[0].as_dict()

    @api.get("/api/compare")
    def compare(ids: str = Query(..., description="ID товаров через запятую")) -> dict:
        wanted = {item.strip() for item in ids.split(",") if item.strip()}
        products = [item for item in catalog.all() if item.id in wanted]
        if len(products) < 2:
            raise HTTPException(status_code=400, detail="Укажите минимум два существующих товара")
        return {"products": [item.as_dict() for item in products[:3]]}

    static_dir = Path(__file__).resolve().parent.parent / "web"
    if static_dir.exists():
        api.mount("/", StaticFiles(directory=static_dir, html=True), name="web")
    return api


app = create_app()
