from urllib.parse import urlparse
import json
import hashlib
from pathlib import Path

from ..config import Settings
from ..models import Seller
from .external import CrawlPlan, LocalSiteConnector


def discovery_status(settings: Settings) -> list[dict]:
    """Saved checkpoint counts are URLs, not products or a coverage percentage."""
    rows = []
    for connector in build_connectors(settings):
        row = {'source': connector.name, 'name': connector.seller.name,
               'website': connector.seller.website, 'pending_urls': None}
        path = connector.checkpoint_path
        if path and path.exists():
            try:
                checkpoint = json.loads(path.read_text(encoding='utf-8'))
                expected = {'starts': connector.start_urls, 'max_depth': connector.plan.max_depth, 'version': 1}
                if checkpoint.get('signature') == expected:
                    row['pending_urls'] = len({url for url, depth in checkpoint['queue']})
            except (OSError, ValueError, KeyError, TypeError):
                pass
        rows.append(row)
    return rows


def build_connectors(settings: Settings, catalog_path=None) -> list:
    """Free background sources only. Paid APIs are never enabled implicitly."""
    connectors = []
    stores = json.loads(settings.stores_path.read_text(encoding='utf-8')).get('stores', []) if settings.stores_path.exists() else []
    ids = set()
    for store in stores:
        if not store.get('enabled', True):
            continue
        if store['id'] in ids:
            raise ValueError('Повторяется ID магазина: ' + store['id'])
        ids.add(store['id'])
        lat, lon = store.get('latitude'), store.get('longitude')
        if (lat is None) != (lon is None) or (lat is not None and not (-90 <= lat <= 90 and -180 <= lon <= 180)):
            raise ValueError('Некорректные координаты: ' + store['id'])
        seller = Seller('store:' + store['id'], store['name'], store.get('city', settings.city),
                        store.get('address', ''), store['website'], lat, lon)
        urls = store.get('catalog_urls') or [store['website']]
        host = urlparse(store['website']).netloc
        if not host or any(urlparse(url).scheme not in {'http', 'https'} or urlparse(url).netloc != host for url in urls):
            raise ValueError('Стартовые страницы должны принадлежать сайту магазина: ' + store['id'])
        plan = CrawlPlan(**store.get('crawl', {}))
        checkpoint = Path('data/crawl-state') / (hashlib.sha256(store['id'].encode()).hexdigest()[:20] + '.json')
        connectors.append(LocalSiteConnector('store:' + store['id'], seller, urls[0], plan, start_urls=urls, checkpoint_path=checkpoint))
    for index, template in enumerate(settings.local_site_search_urls, 1):
        host = urlparse(template).netloc or f'local-site-{index}'
        identity = hashlib.sha256(template.encode()).hexdigest()[:12]
        seller = Seller(f'local-{identity}', host, settings.city, website=f'{urlparse(template).scheme}://{host}')
        connectors.append(LocalSiteConnector(f'local-site:{host}', seller, template,
                                             CrawlPlan()))
    return connectors
