"""Connectors for permitted external sources.

The project never treats a three-page sample as an exhaustive search. A connector
either walks every discovered pagination page (until the source says there are no
more pages) or reports that it has only a partial result. Crawls run in the
background and feed the local index used by the fast user-facing search.
"""
import asyncio
import json
import math
import re
import hashlib
import gzip
import logging
from pathlib import Path
from collections import deque
from datetime import datetime, timezone
from dataclasses import dataclass, replace
from html.parser import HTMLParser
from html import unescape
from typing import Any
from urllib.parse import quote_plus, urljoin, urlparse, unquote
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree

import aiohttp
from bs4 import BeautifulSoup

from ..models import Offer, Product, Seller
from ..normalization import normalize, memory_specs, source_identity
from ..search import SearchCriteria, detect_category, parse_query, product_category
from .base import SourceResult, PageObservation


class CrawlRobots(RobotFileParser):
    """RobotFileParser groups plus wildcard/end-anchor and longest-rule matching."""

    def can_fetch(self, useragent, url):
        if self.disallow_all:
            return False
        if self.allow_all:
            return True
        specific = [e for e in self.entries if any(a != '*' and a.lower() in useragent.lower() for a in e.useragents)]
        entry = max(specific, key=lambda e: max(len(a) for a in e.useragents), default=None)
        if entry is None:
            entry = self.default_entry or next((e for e in self.entries if '*' in e.useragents), None)
        if entry is None:
            return True
        parsed = urlparse(url)
        target = unquote(parsed.path or '/') + (('?' + unquote(parsed.query)) if parsed.query else '')
        matches = []
        for rule in entry.rulelines:
            path = unquote(rule.path)
            anchored = path.endswith('$') or getattr(rule, 'fullmatch', False)
            if path.endswith('$'):
                path = path[:-1]
            pattern = '^' + '.*'.join(re.escape(part) for part in path.split('*')) + ('$' if anchored else '')
            if re.search(pattern, target):
                matches.append((len(path.replace('*', '')), rule.allowance))
        return max(matches, default=(0, True))[1]


class _PageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links: set[str] = set()
        self.product_links: set[str] = set()
        self.jsonld: list[str] = []
        self._in_jsonld = False
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'a' and attrs.get('href'):
            self.links.add(attrs['href'])
            if 'item__image' in attrs.get('class', '').split() or '/product/' in attrs['href']:
                self.product_links.add(attrs['href'])
        if tag == 'script' and attrs.get('type', '').lower() == 'application/ld+json':
            self._in_jsonld, self._buf = True, []

    def handle_data(self, data):
        if self._in_jsonld:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == 'script' and self._in_jsonld:
            self.jsonld.append(''.join(self._buf))
            self._in_jsonld = False


def _json_objects(value: Any):
    if isinstance(value, list):
        for item in value:
            yield from _json_objects(item)
    elif isinstance(value, dict):
        kind = value.get('@type')
        kinds = kind if isinstance(kind, list) else [kind]
        if any(str(k).rstrip('/').rsplit('/', 1)[-1] == 'Product' for k in kinds):
            yield value
        for child in value.values():
            if isinstance(child, (list, dict)):
                yield from _json_objects(child)


def parse_jsonld_products(html: str, source: str, seller: Seller, page_url: str) -> list[Product]:
    """Extracts only documented JSON-LD Product/Offer fields from a shop page."""
    parser = _PageParser()
    parser.feed(html)
    result = []
    for raw in parser.jsonld:
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        for item in _json_objects(data):
            name = unescape(str(item.get('name', ''))).strip()
            if not name:
                continue
            brand = item.get('brand', {})
            if isinstance(brand, list):
                brand = brand[0] if brand else {}
            brand = brand.get('name', '') if isinstance(brand, dict) else str(brand)
            if not brand:
                brand = next(iter(sorted(parse_query(name).brands)), '')
            identity = str(item.get('sku') or item.get('mpn') or source_identity(name))
            product_id = source + ':' + hashlib.sha256(identity.encode()).hexdigest()[:20]
            specs = dict(parse_query(name).attributes)
            specs.update(memory_specs(name, product_category(name)))
            for prop in item.get('additionalProperty', []) if isinstance(item.get('additionalProperty', []), list) else []:
                if isinstance(prop, dict) and prop.get('name'):
                    specs[str(prop['name']).strip().casefold()] = prop.get('value')
            offer = item.get('offers', {})
            if isinstance(offer, list):
                offer = offer[0] if offer else {}
            if not isinstance(offer, dict):
                continue
            if 'price' not in offer and isinstance(offer.get('offers'), list):
                # Use an actual offer, never turn AggregateOffer.lowPrice into
                # a guaranteed price for all variants.
                offer = next((entry for entry in offer['offers'] if isinstance(entry, dict) and entry.get('price')), {})
            try:
                price_text = re.sub(r'\s+', '', str(offer.get('price', 0))).replace(',', '.')
                if str(offer.get('priceCurrency', 'RUB')).upper() in {'RUB', 'RUR'}:
                    price_text = re.sub(r'(?:RUB|RUR|руб\.?|₽|P|Р)$', '', price_text, flags=re.I)
                price = float(price_text)
            except ValueError:
                price = 0
            if not math.isfinite(price) or price <= 0:
                continue
            description = unescape(str(item.get('description') or ''))
            if '<' in description:
                description = BeautifulSoup(description, 'html.parser').get_text(' ', strip=True)
            product = Product(product_id, brand, name, product_category(name) or detect_category(str(item.get('category') or '')) or 'other', price,
                              description, specs=specs)
            availability = str(offer.get('availability', '')).lower().rsplit('/', 1)[-1]
            availability = {'instock': 'in_stock', 'outofstock': 'out_of_stock',
                            'discontinued': 'removed', 'soldout': 'out_of_stock',
                            'preorder': 'preorder', 'backorder': 'preorder'}.get(availability, 'unknown')
            condition = str(offer.get('itemCondition') or item.get('itemCondition') or '').rsplit('/', 1)[-1]
            product.offers = [Offer(f'{product_id}:offer', product_id, seller.id, price, None,
                                    availability, urljoin(page_url, str(offer.get('url') or item.get('url') or page_url)),
                                    datetime.now(timezone.utc).isoformat(), source=source,
                                    currency=str(offer.get('priceCurrency') or 'RUB').replace('RUR', 'RUB'),
                                    originality='seller_claim' if parse_query(name).original_only else 'unknown',
                                    condition={'NewCondition': 'new', 'UsedCondition': 'used'}.get(condition, 'unknown'))]
            result.append(product)
    return result


_OC_AVAIL = (('нет в наличии', 'OutOfStock'), ('в наличии', 'InStock'), ('есть', 'InStock'),
             ('под заказ', 'PreOrder'), ('предзаказ', 'PreOrder'), ('срок поставки', 'PreOrder'), ('ожидается', 'PreOrder'))


def parse_opencart_product(html: str) -> dict | None:
    """Карточка OpenCart без микроразметки (SearchFast v2): h1, «Производитель», «Код товара»,
    «Наличие» и цена (со скидкой, если есть). Возвращает объект в форме JSON-LD Product или None."""
    if 'id="product"' not in html or '<h1' not in html:
        return None
    soup = BeautifulSoup(html, 'html.parser')
    h1 = soup.find('h1')
    if not h1 or not h1.get_text(strip=True):
        return None
    block = h1.find_parent(class_=re.compile(r'col-sm-4|product-info|product-right')) or h1.parent
    text = block.get_text('\n', strip=True)
    item = {'@type': 'Product', 'name': h1.get_text(' ', strip=True)}
    m = re.search(r'Производитель:\s*\n?\s*([^\n]+)', text)
    if m:
        item['brand'] = m.group(1).strip()
    m = re.search(r'(?:Код товара|Модель|Артикул):\s*\n?\s*([^\n]+)', text, re.I)
    if m:
        item['sku'] = m.group(1).strip()
    avail = ''
    m = re.search(r'Наличие:\s*\n?\s*([^\n]+)', text)
    if m:
        low = m.group(1).lower()
        avail = next((code for word, code in _OC_AVAIL if word in low), '')
    prices = re.findall(r'(?:Цена со скидкой|Цена)[^\d\n]{0,20}\n?\s*([\d\s]+(?:[.,]\d{1,2})?)\s*(?:р\.?|руб|₽)', text, re.I)
    if not prices:
        prices = re.findall(r'^\s*([\d\s]{3,}(?:[.,]\d{1,2})?)\s*(?:р\.?|руб\.?|₽)\s*$', text, re.M | re.I)
    if not prices:
        return None
    price = re.sub(r'\s+', '', prices[-1]).replace(',', '.')        # последняя — со скидкой
    desc = soup.find(id='tab-description')
    if desc:
        item['description'] = desc.get_text(' ', strip=True)[:4000]
    spec = soup.find(id='tab-specification')
    if spec:
        props = []
        for row in spec.find_all('tr'):
            cells = [c.get_text(' ', strip=True) for c in row.find_all('td')]
            if len(cells) == 2 and cells[0]:
                props.append({'@type': 'PropertyValue', 'name': cells[0], 'value': cells[1]})
        if props:
            item['additionalProperty'] = props
    item['offers'] = {'@type': 'Offer', 'price': price, 'priceCurrency': 'RUB',
                      'availability': 'https://schema.org/' + avail if avail else ''}
    return item


def parse_structured_products(html: str, source: str, seller: Seller, page_url: str) -> list[Product]:
    """Read JSON-LD or scoped HTML microdata without mixing recommended items."""
    products = parse_jsonld_products(html, source, seller, page_url)
    if not products and 'itemscope' not in html:
        oc = parse_opencart_product(html)
        if oc:
            encoded = json.dumps(oc, ensure_ascii=False).replace('</', '<\\/')
            return parse_jsonld_products('<script type="application/ld+json">' + encoded + '</script>', source, seller, page_url)
    if products or 'itemscope' not in html:
        return products
    soup = BeautifulSoup(html, 'html.parser')

    def read_scope(scope):
        value = {'@type': str(scope.get('itemtype', '')).rstrip('/').rsplit('/', 1)[-1]}
        for node in scope.select('[itemprop]'):
            if node.find_parent(attrs={'itemscope': True}) is not scope:
                continue
            if node.has_attr('itemscope'):
                item = read_scope(node)
            else:
                item = next((node.get(key) for key in ('content', 'href', 'src', 'datetime') if node.get(key) is not None), None)
                if item is None:
                    item = node.get_text(' ', strip=True)
            for key in str(node.get('itemprop', '')).split():
                if key in value:
                    if value[key] == item:
                        continue
                    value[key] = value[key] + [item] if isinstance(value[key], list) else [value[key], item]
                else:
                    value[key] = item
        return value

    raw = [read_scope(scope) for scope in soup.select('[itemscope][itemtype]')
           if str(scope.get('itemtype')).rstrip('/').rsplit('/', 1)[-1] == 'Product']
    # A card without a URL may use the current page only when it is the sole product.
    if len(raw) > 1:
        raw = [p for p in raw if p.get('url') or isinstance(p.get('offers'), dict) and p['offers'].get('url')]
    encoded = json.dumps(raw, ensure_ascii=False).replace('</', '<\\/')
    return parse_jsonld_products('<script type="application/ld+json">' + encoded + '</script>', source, seller, page_url)


@dataclass(slots=True)
class CrawlPlan:
    max_pages: int = 1000
    concurrency: int = 2
    max_depth: int = 20
    request_timeout: float = 15.0
    respect_robots: bool = True
    request_delay: float = 1.0
    price_review_below: float = 0.0
    # Ограничение обхода разделами каталога (SearchFast v2). Пусто — весь сайт.
    # Внутри разделов ссылки обходятся как обычно; карточки товаров вне разделов
    # загружаются, но ссылки с них дальше не раскрываются. Sitemap не читается.
    path_prefixes: tuple = ()

    def __post_init__(self):
        if self.max_pages < 1 or self.concurrency < 1 or self.max_depth < 0 or self.request_timeout <= 0 or self.request_delay < 0 or self.price_review_below < 0:
            raise ValueError('Некорректные ограничения обхода')


class LocalSiteConnector:
    """Crawls a configured local shop's search pages and product pages."""

    def __init__(self, name: str, seller: Seller, search_url_template: str,
                 plan: CrawlPlan | None = None, start_urls: list[str] | None = None,
                 checkpoint_path: Path | None = None, verification_only: bool = False):
        self.name, self.seller, self.template = name, seller, search_url_template
        self.plan = plan or CrawlPlan()
        self.start_urls = start_urls or [search_url_template]
        self.checkpoint_path = checkpoint_path
        self._checkpoint = None
        self.pending_pages = 0
        self.verification_only = verification_only

    async def verify_urls(self, urls):
        host = urlparse(self.template).netloc
        urls = [u for u in urls if urlparse(u).netloc == host and urlparse(u).scheme in {'http', 'https'}]
        if not urls:
            return SourceResult(self.name)
        connector = LocalSiteConnector(self.name, self.seller, urls[0],
                                       replace(self.plan, max_pages=len(urls) * 4), start_urls=urls, verification_only=True)
        return await connector.search('', parse_query(''))

    def commit_checkpoint(self):
        """Called only after the corresponding products are committed to SQLite."""
        if self.checkpoint_path is not None and self._checkpoint is not None:
            self.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.checkpoint_path.with_suffix('.tmp')
            temporary.write_text(json.dumps(self._checkpoint, ensure_ascii=False), encoding='utf-8')
            temporary.replace(self.checkpoint_path)
            self._checkpoint = None

    async def search(self, query: str, criteria: SearchCriteria) -> SourceResult:
        self._checkpoint = None
        starts = [url.format(query=quote_plus(query), page=1).strip() for url in self.start_urls]
        start = starts[0]
        origin = urlparse(start)
        root = f'{origin.scheme}://{origin.netloc}'
        queue = deque((url, 0) for url in starts)
        seen = set(starts)
        visited = set()
        signature = {'starts': starts, 'max_depth': self.plan.max_depth, 'version': 1}
        if self.checkpoint_path and self.checkpoint_path.exists():
            try:
                saved = json.loads(self.checkpoint_path.read_text(encoding='utf-8'))
                if saved.get('signature') == signature and saved.get('queue'):
                    queue = deque(sorted(((url, depth) for url, depth in saved['queue']),
                                         key=lambda entry: '/product/' not in urlparse(entry[0]).path))
                    visited = set(saved['visited'])
                    seen = visited | {url for url, _ in queue}
                    logging.info('%s: продолжение обхода, осталось ссылок %s', self.name, len(queue))
            except (OSError, ValueError, KeyError, TypeError):
                logging.warning('%s: очередь не прочитана, начинаем обход заново', self.name)
        # Refresh roots even while a large discovery queue is unfinished.
        # Previously visited product URLs stay skipped; newly linked URLs are added.
        if not self.verification_only:
            for url in reversed(starts):
                visited.discard(url)
                queue.appendleft((url, 0))
        products = {}
        observations = []
        candidates = set()
        warnings: list[str] = []
        scanned = 0
        limited_depth = False
        blocked = False
        timeout = aiohttp.ClientTimeout(total=self.plan.request_timeout)
        agent = 'AppResearchBot'
        async with aiohttp.ClientSession(timeout=timeout, headers={'User-Agent': agent + '/0.2'}) as session:
            robots = CrawlRobots(root + '/robots.txt')
            robots.parse([])
            if self.plan.respect_robots:
                try:
                    async with session.get(robots.url, allow_redirects=False) as response:
                        if response.status == 200:
                            lines = (await response.text(errors='ignore')).splitlines()
                            first_directive = next((line.strip().lower() for line in lines if line.strip() and not line.startswith('#')), '')
                            if first_directive.startswith(('allow:', 'disallow:')):
                                lines.insert(0, 'User-agent: *')
                            robots.parse(lines)
                        elif response.status not in {404, 410}:
                            return SourceResult(self.name, sellers=[self.seller], warnings=[f'Обход не начат: robots.txt HTTP {response.status}'])
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    return SourceResult(self.name, sellers=[self.seller], warnings=['Обход не начат: robots.txt недоступен'])
            for sitemap in ([] if self.verification_only or self.plan.path_prefixes else robots.site_maps() or []):
                if urlparse(sitemap).netloc == origin.netloc and urlparse(sitemap).scheme in {'http', 'https'}:
                    visited.discard(sitemap)
                    seen.add(sitemap)
                    queue.appendleft((sitemap, 0))
            delay = max(self.plan.request_delay, robots.crawl_delay(agent) or 0)
            rate = robots.request_rate(agent)
            if rate and rate.requests:
                delay = max(delay, rate.seconds / rate.requests)
            lock = asyncio.Lock()
            last_request = asyncio.get_running_loop().time()

            async def fetch(url, depth):
                nonlocal last_request
                async with lock:
                    await asyncio.sleep(max(0, last_request + delay - asyncio.get_running_loop().time()))
                    last_request = asyncio.get_running_loop().time()
                try:
                    async with session.get(url, allow_redirects=False) as response:
                        if response.status in {301, 302, 303, 307, 308} and response.headers.get('Location'):
                            observations.append(PageObservation(url, 'redirect'))
                            target = urljoin(url, response.headers['Location']).strip().split('#', 1)[0]
                            parsed = urlparse(target)
                            if parsed.scheme in {'http', 'https'} and parsed.netloc == origin.netloc and target not in seen and depth < 3:
                                seen.add(target)
                                queue.appendleft((target, depth + 1))
                                return url, depth, '', ''
                        if response.status != 200:
                            observations.append(PageObservation(url, {404: 'missing', 410: 'gone'}.get(response.status, 'error')))
                            return url, depth, '', f'HTTP {response.status}'
                        compressed = urlparse(url).path.endswith('.xml.gz')
                        if not compressed and not any(kind in response.headers.get('Content-Type', '').lower() for kind in ('html', 'xml')):
                            return url, depth, '', ''
                        if compressed:
                            data = await response.read()
                            if data.startswith(b'\x1f\x8b'):
                                data = gzip.decompress(data)
                            return url, depth, data.decode('utf-8', errors='replace'), ''
                        return url, depth, await response.text(errors='ignore'), ''
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError, EOFError) as exc:
                    observations.append(PageObservation(url, 'error'))
                    return url, depth, '', str(exc) or 'Тайм-аут'

            while queue and scanned < self.plan.max_pages:
                batch = []
                while queue and len(batch) < min(self.plan.concurrency, self.plan.max_pages - scanned):
                    url, depth = queue.popleft()
                    if url in visited:
                        continue
                    visited.add(url)
                    if self.plan.respect_robots and not robots.can_fetch(agent, url):
                        blocked = True
                        observations.append(PageObservation(url, 'blocked'))
                        continue
                    batch.append((url, depth))
                scanned += len(batch)
                for url, depth, html, error in await asyncio.gather(*(fetch(*item) for item in batch)):
                    if error:
                        if len(warnings) < 20:
                            warnings.append(f'{url}: {error}')
                        continue
                    is_sitemap = html.lstrip().startswith(('<?xml', '<urlset', '<sitemapindex'))
                    try:
                        # Large sitemap files contain URLs, never product prices.
                        # Do not build a second, expensive HTML tree for them.
                        extracted = [] if is_sitemap else parse_structured_products(html, self.name, self.seller, url)
                    except (ValueError, TypeError, AttributeError) as exc:
                        if len(warnings) < 20:
                            warnings.append(f'{url}: ошибка разметки {type(exc).__name__}')
                        extracted = []
                    product_links = set()
                    found = False
                    for product in extracted:
                        candidates.add(product.id)
                        offer = product.offers[0]
                        product_links.add(offer.url)
                        if urlparse(offer.url).path.rstrip('/') != urlparse(url).path.rstrip('/'):
                            continue  # Listing snippets are candidates, not checked product pages.
                        if offer.price < self.plan.price_review_below:
                            offer.availability = 'price_unverified'
                        products[product.id] = product
                        found = True
                    observations.append(PageObservation(url, 'found' if found else 'unparsed'))
                    if self.verification_only:
                        continue
                    if is_sitemap:
                        try:
                            xml = ElementTree.fromstring(html)
                            links = {node.text.strip() for entry in xml for node in entry
                                     if node.tag.rsplit('}', 1)[-1] == 'loc' and node.text}
                        except ElementTree.ParseError:
                            warnings.append('Не удалось прочитать карту сайта: ' + url)
                            links = set()
                    else:
                        parser = _PageParser(); parser.feed(html)
                        links = parser.links
                        product_links.update(urljoin(url, link.strip()).split('#', 1)[0] for link in parser.product_links)
                        if any(marker in html for marker in ('p-thumbs-name', 'product-name', 'product-thumb__name', 'product-title', 'product-item-title', 'caption', 'products-preview-description__name')):
                            soup = BeautifulSoup(html, 'html.parser')
                            product_links.update(urljoin(url, node['href']).split('#', 1)[0] for node in
                                                 soup.select('.p-thumbs-name a[href], .product-name a[href], a.product-thumb__name[href], a.product-title[href], .product-item-title a[href], .product-thumb .caption h4 a[href], a.products-preview-description__name[href]'))
                    prefixes = tuple(self.plan.path_prefixes)
                    def in_scope(path):
                        return not prefixes or any(path.startswith(p) for p in prefixes)
                    if not in_scope(urlparse(url).path):
                        continue  # карточка вне разделов — лист обхода
                    for link in sorted(links | product_links):
                        absolute = urljoin(url, link.strip()).split('#', 1)[0]
                        parsed = urlparse(absolute)
                        if parsed.scheme not in {'http', 'https'} or parsed.netloc != origin.netloc or absolute in visited:
                            continue
                        if not in_scope(parsed.path) and absolute not in product_links:
                            continue
                        if re.search(r'\.(?:png|jpg|jpeg|webp|svg|gif|pdf|css|js|zip|mp4)$', parsed.path, re.I):
                            continue
                        if depth >= self.plan.max_depth:
                            limited_depth = True
                            continue
                        if absolute in product_links or '/product/' in parsed.path:
                            # Promote candidates already discovered in a sitemap.
                            queue.appendleft((absolute, depth + 1))
                        elif absolute not in seen:
                            queue.append((absolute, depth + 1))
                        seen.add(absolute)
                if scanned and scanned % 50 < self.plan.concurrency:
                    logging.info('%s: страниц %s, карточек %s, очередь %s', self.name, scanned, len(products), len(queue))
        pending = list(dict.fromkeys((url, depth) for url, depth in queue if url not in visited))
        self.pending_pages = len(pending)
        if not self.verification_only:
            self._checkpoint = {'signature': signature, 'queue': pending, 'visited': sorted(visited) if pending else []}
        if pending:
            warnings.append(f'Неполный обход: достигнут лимит страниц. Осталось ссылок: {len(pending)}; следующий запуск продолжит обход.')
        if limited_depth:
            warnings.append('Неполный обход: достигнут предел глубины ссылок.')
        if blocked:
            warnings.append('Часть страниц закрыта для обхода в robots.txt.')
        if not products:
            warnings.append('Товары с ценами не найдены. Возможно, сайту нужен отдельный адаптер или выгрузка.')
        if any(p.offers[0].availability == 'price_unverified' for p in products.values()):
            warnings.append(f'Цены ниже {self.plan.price_review_below:g} ₽ требуют ручной проверки и исключены из выдачи.')
        return SourceResult(self.name, list(products.values()), [self.seller], scanned, len(candidates), warnings, observations)


class YandexMapsConnector:
    """Organization discovery via the documented Yandex Maps Organization Search API."""

    name = 'yandex-maps'

    def __init__(self, api_key: str, city: str, results_per_page: int = 100):
        self.api_key, self.city, self.results_per_page = api_key, city, results_per_page

    async def search(self, query: str, criteria: SearchCriteria) -> SourceResult:
        if not self.api_key:
            return SourceResult(self.name, warnings=['Yandex Maps API key is not configured'])
        sellers: list[Seller] = []
        skip, found = 0, None
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            while found is None or skip < found:
                params = {'apikey': self.api_key, 'text': f'{query}, {self.city}', 'type': 'biz',
                          'lang': 'ru_RU', 'results': self.results_per_page, 'skip': skip}
                async with session.get('https://search-maps.yandex.ru/v1/', params=params) as response:
                    if response.status != 200:
                        return SourceResult(self.name, sellers=sellers, scanned_pages=skip // self.results_per_page,
                                            warnings=[f'Yandex Maps HTTP {response.status}'])
                    payload = await response.json(content_type=None)
                features = payload.get('features', [])
                meta = payload.get('properties', {}).get('ResponseMetaData', {}).get('SearchResponse', {})
                found = int(meta.get('found', 0))
                if not features:
                    break
                for feature in features:
                    props = feature.get('properties', {})
                    company = props.get('CompanyMetaData', {})
                    oid = str(company.get('id') or props.get('uri') or f'{self.name}:{len(sellers)}')
                    address = str(company.get('address') or props.get('description') or '')
                    coordinates = feature.get('geometry', {}).get('coordinates', [None, None])
                    sellers.append(Seller(oid, str(company.get('name') or props.get('name') or query),
                                          self.city, address, str(company.get('url') or ''),
                                          coordinates[1] if len(coordinates) > 1 else None,
                                          coordinates[0] if coordinates else None))
                skip += len(features)
                if len(features) < self.results_per_page:
                    break
        return SourceResult(self.name, sellers=sellers, scanned_pages=max(1, skip // self.results_per_page),
                            warnings=['Yandex Maps provides organizations; product/menu pages must be crawled from each seller website'])


class AvitoConnector:
    """Adapter boundary for a permitted Avito feed/export, never an HTML bypass."""

    name = 'avito'

    def __init__(self, feed_url: str = ''):
        self.feed_url = feed_url

    async def search(self, query: str, criteria: SearchCriteria) -> SourceResult:
        if not self.feed_url:
            return SourceResult(self.name, warnings=['Configure an authorized Avito feed/export before enabling this source'])
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(self.feed_url) as response:
                    if response.status != 200:
                        return SourceResult(self.name, warnings=[f'Avito feed HTTP {response.status}'])
                    payload = await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            return SourceResult(self.name, warnings=[f'Avito feed unavailable: {exc}'])
        rows = payload.get('items', payload) if isinstance(payload, dict) else payload
        products, sellers = [], {}
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or not row.get('id') or not row.get('title'):
                continue
            seller_id = f"avito-seller:{row.get('seller_id') or row.get('seller_name') or 'unknown'}"
            sellers[seller_id] = Seller(seller_id, str(row.get('seller_name') or 'Avito seller'),
                                        str(row.get('city') or ''), str(row.get('address') or ''),
                                        latitude=row.get('latitude'), longitude=row.get('longitude'))
            product_id = f"avito:{row['id']}"
            try:
                price = float(str(row.get('price', 0)).replace(' ', '').replace(',', '.'))
            except ValueError:
                continue
            offer = Offer(f"{product_id}:offer", product_id, seller_id, price,
                          row.get('quantity', 1), 'in_stock' if row.get('availability', True) else 'unknown',
                          str(row.get('url') or ''), str(row.get('updated_at') or ''),
                          source=self.name, condition=str(row.get('condition') or 'used'),
                          originality=str(row.get('originality') or 'unknown'))
            products.append(Product(product_id, str(row.get('brand') or ''), str(row['title']),
                                    str(row.get('category') or 'other'), price,
                                    str(row.get('description') or ''), dict(row.get('specs') or {}), [offer]))
        return SourceResult(self.name, products, list(sellers.values()), 1, len(products))
