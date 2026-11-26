import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timezone
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.database import Database
from app.index import IndexRepository, initialize_index
from app.links import avito_search_url
from app.models import Offer, Product, Seller
from app.presentation import format_product
from app.refresh import SourceRefreshService
from app.search import parse_query, rank_products
from app.sources.base import SourceResult
from app.sources.external import CrawlPlan, CrawlRobots, LocalSiteConnector, parse_jsonld_products, parse_structured_products
from app.sources.registry import build_connectors
from app.sources.coordinator import SearchCoordinator


def settings_at(folder):
    return Settings('', folder / 'test.sqlite3', 'Симферополь', '', '', 30, (),
                    stores_path=folder / 'stores.json', demo_mode=False)


class IndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.settings = settings_at(Path(self.tmp.name))
        self.database = Database(self.settings.database_path)
        self.seller = Seller('s', 'Магазин', 'Симферополь', latitude=44.95, longitude=34.10)
        self.product = Product('test-product', 'Apple', 'Power Adapter USB-C', 'charger',
                               specs={'connector': 'USB-C', 'compatible_models': ['iPhone 15'], 'power_w': 20},
                               offers=[Offer('test-offer', 'test-product', 's', 3000, None, 'in_stock',
                                             source='store:test', updated_at='2026-10-28T00:00:00+00:00')])

    def tearDown(self):
        self.database.close()
        self.tmp.cleanup()

    def save(self):
        self.database.save_source_result(SourceResult('store:test', [self.product], [self.seller], 5, 1))

    def test_api_reads_updates_without_restart_and_never_calls_external_sources(self):
        api = create_app(settings=self.settings)
        with TestClient(api) as client, patch('app.sources.external.LocalSiteConnector.search', side_effect=AssertionError('network')):
            self.assertEqual(client.get('/api/search', params={'q': 'Apple USB-C'}).json()['results'], [])
            self.save()
            result = client.get('/api/search', params={'q': 'Apple USB-C', 'lat': 44.95, 'lon': 34.10, 'sort': 'distance'}).json()
            self.assertEqual(result['results'][0]['offer']['price'], 3000)
            self.assertEqual(result['results'][0]['distance_km'], 0)
            self.assertEqual(result['criteria']['sort'], 'distance')
            self.product.offers[0].price = 2500
            self.save()
            result = client.get('/api/search', params={'q': 'Apple USB-C'}).json()
            self.assertEqual(result['results'][0]['offer']['price'], 2500)
            self.assertEqual(client.get('/api/products/test-product').status_code, 200)
            summary = client.get('/api/catalog-summary').json()
            self.assertEqual(summary['products'], 1)
            self.assertEqual(summary['stores'][0]['name'], 'Магазин')
            self.assertEqual(summary['stores'][0]['products'], 1)
            self.assertIn('avito.ru', result['avito_url'])
            self.assertEqual(client.get('/api/sources').json()[0]['scanned_pages'], 5)
            self.assertEqual(client.get('/api/search', params={'q': 'Apple', 'sort': 'distance'}).status_code, 422)
            self.assertEqual(client.get('/api/search', params={'q': 'Apple', 'lat': 100, 'lon': 0}).status_code, 422)

    def test_roundtrip_preserves_characteristic_types_geography_and_demo_flag(self):
        self.save()
        products, sellers = IndexRepository(self.settings.database_path).snapshot()
        self.assertEqual(products[0].specs['compatible_models'], ['iPhone 15'])
        self.assertEqual(products[0].specs['power_w'], 20)
        self.assertEqual(sellers[0].latitude, 44.95)
        self.assertIsNone(products[0].offers[0].quantity)
        initialize_index(replace(self.settings, demo_mode=True), Path('data/catalog.json'))
        only_real = IndexRepository(self.settings.database_path, include_demo=False).all()
        self.assertEqual([p.id for p in only_real], ['test-product'])
        self.assertTrue(any(o.is_demo for p in IndexRepository(self.settings.database_path).all() for o in p.offers))

    def test_refresh_failure_preserves_old_prices_and_records_warning(self):
        self.save()
        class Offline:
            name = 'store:test'
            async def search(self, *_):
                raise RuntimeError('offline')
        asyncio.run(SourceRefreshService([Offline()], self.database).refresh(''))
        products, _ = self.database.read_catalog()
        self.assertEqual(products[0].offers[0].price, 3000)
        self.assertEqual(products[0].offers[0].updated_at, '2026-10-28T00:00:00+00:00')
        self.assertIn('offline', self.database.source_status()[0]['warnings'][0])

    def test_distance_and_price_sort_use_different_offer_orders(self):
        far = Seller('far', 'Дальний', 'Симферополь', latitude=45.0, longitude=34.15)
        self.product.offers.append(Offer('cheaper', 'test-product', 'far', 2000, source='store:far', updated_at=datetime.now(timezone.utc).isoformat()))
        criteria = parse_query('Apple USB-C')
        criteria.latitude, criteria.longitude = 44.95, 34.10
        criteria.sort = 'distance'
        self.assertEqual(rank_products([self.product], criteria, sellers=[self.seller, far])[0].offer.id, 'test-offer')
        criteria.sort = 'price'
        self.assertEqual(rank_products([self.product], criteria, sellers=[self.seller, far])[0].offer.id, 'cheaper')

    def test_paid_keys_do_not_activate_sources_in_free_mode(self):
        self.assertEqual(build_connectors(replace(self.settings, yandex_maps_api_key='unused', avito_feed_url='https://unused.test')), [])

    def test_external_text_is_escaped_and_avito_query_encoded(self):
        self.product.model = '<script>alert(1)</script>'
        rendered = format_product(self.product)
        self.assertNotIn('<script>', rendered)
        self.assertIn('&lt;script&gt;', rendered)
        from urllib.parse import parse_qs, urlparse
        self.assertEqual(parse_qs(urlparse(avito_search_url('Apple & USB-C')).query)['q'], ['Apple & USB-C'])

    def test_dedup_keeps_different_models_and_characteristics_separate(self):
        a = Product('a', 'Apple', 'iPhone 16 128GB', specs={'color': 'black'})
        b = Product('b', 'Apple', 'iPhone 16 256GB', specs={'color': 'black'})
        c = Product('c', 'Apple', 'iPhone 16 128GB', specs={'color': 'white'})
        d = Product('d', 'Apple', 'iPhone 16 128GB', specs={'color': 'black'})
        self.assertEqual(len(SearchCoordinator._merge_duplicates([a, b, c, d])), 3)

    def test_store_charger_category_does_not_turn_lightning_cable_into_adapter(self):
        cable = Product('c', 'Apple', 'Apple Usb-C to lightning 2m', 'charger',
                        specs={'connector': 'USB-C'}, offers=[Offer('o', 'c', 's', 1990)])
        self.assertEqual(rank_products([cable], parse_query('зарядка Apple USB-C')), [])

    def test_expanded_catalog_keeps_accessories_out_of_device_results(self):
        from app.search import product_category
        examples = [
            ('Адаптер питания для ноутбуков HP', 'charger'),
            ('Аккумулятор для ноутбука ASUS A32-K52', 'battery'),
            ('Кабель Apple USB-C для зарядки Apple Watch', 'cable'),
            ('Флеш-карта Remax USB-AUSB-C 64GB', 'flash_drive'),
            ('Ноутбук ASUS VivoBook с SSD 512GB', 'laptop'),
            ('Apple MacBook Air 13 M2', 'laptop'),
        ]
        for title, category in examples:
            with self.subTest(title=title):
                self.assertEqual(product_category(title), category)
        battery = Product('b', 'ASUS', examples[1][0], 'laptop', offers=[Offer('b', 'b', 's', 1700)])
        self.assertEqual(rank_products([battery], parse_query('ноутбук до 100000')), [])


class CrawlerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.robots = 'User-agent: *\nDisallow: /blocked\nDisallow: /*?sort=*\n'
        async def handle(request):
            self.requests.append(request.path_qs)
            if request.path == '/robots.txt':
                return web.Response(text=self.robots + f'Sitemap: {self.root}/sitemap.xml\n')
            if request.path == '/redirect':
                raise web.HTTPFound('/p/2')
            if request.path == '/blocked-redirect':
                raise web.HTTPFound('/blocked')
            if request.path == '/missing':
                raise web.HTTPNotFound()
            if request.path == '/gone':
                raise web.HTTPGone()
            if request.path == '/offline':
                raise web.HTTPServiceUnavailable()
            if request.path == '/compressed.xml.gz':
                import gzip
                return web.Response(body=gzip.compress(f'<urlset><url><loc>{self.root}/p/6</loc></url></urlset>'.encode()), content_type='application/gzip')
            if request.path == '/sitemap.xml':
                return web.Response(text=f'<urlset><url><loc>{self.root}/orphan</loc></url></urlset>', content_type='application/xml')
            if request.path == '/':
                return web.Response(text='<a href="/p/1">1</a><a href="/blocked">no</a><a href="/?sort=price">sort</a><a href="https://outside.invalid/">outside</a>', content_type='text/html')
            if request.path == '/listing':
                card_class = getattr(self, 'card_class', 'item__image')
                return web.Response(text=f'<a href="/p/1">general</a><a class="{card_class}" href="/p/6">product</a>', content_type='text/html')
            n = int(request.path.rsplit('/', 1)[-1]) if request.path.startswith('/p/') else 10
            product = {'@type': 'Product', 'sku': str(n), 'name': f'Apple Power Adapter USB-C {n}',
                       'brand': [{'@type': 'Brand', 'name': 'Apple'}],
                       'offers': {'price': 1000 + n, 'priceCurrency': 'RUB', 'availability': 'https://schema.org/InStock'}}
            html = '<script type="application/ld+json">' + json.dumps(product) + '</script>'
            if n < 6:
                html += f'<a href="/p/{n+1}">Next</a><a href="/p/{n}#reviews">self</a>'
            return web.Response(text=html, content_type='text/html')
        app = web.Application()
        app.router.add_get('/{path:.*}', handle)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, '127.0.0.1', 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.root = f'http://127.0.0.1:{port}'
        self.seller = Seller('test', 'Test', 'Симферополь')

    async def asyncTearDown(self):
        await self.runner.cleanup()

    def connector(self, **kwargs):
        return LocalSiteConnector('test', self.seller, self.root + '/', CrawlPlan(request_delay=0, **kwargs))

    async def test_crawl_follows_six_pages_and_sitemap_without_fetching_disallowed_links(self):
        result = await self.connector().search('', parse_query(''))
        self.assertEqual(len(result.products), 7)
        self.assertIn('/p/6', self.requests)
        self.assertIn('/orphan', self.requests)
        self.assertNotIn('/blocked', self.requests)
        self.assertNotIn('/?sort=price', self.requests)
        self.assertEqual(result.products[0].brand, 'Apple')
        self.assertEqual(result.products[0].category, 'charger')
        self.assertTrue(result.products[0].offers[0].updated_at)

    async def test_page_and_depth_caps_are_reported(self):
        result = await self.connector(max_pages=3).search('', parse_query(''))
        self.assertEqual(result.scanned_pages, 3)
        self.assertTrue(any('лимит страниц' in w for w in result.warnings))
        result = await self.connector(max_depth=0).search('', parse_query(''))
        self.assertTrue(any('глубины' in w for w in result.warnings))

    async def test_disallowed_seed_is_not_requested(self):
        self.robots = 'User-agent: *\nDisallow: /\n'
        result = await self.connector().search('', parse_query(''))
        self.assertEqual(result.scanned_pages, 0)
        self.assertEqual(self.requests, ['/robots.txt'])

    async def test_suspicious_prices_kept_for_review_but_not_ranked(self):
        result = await self.connector(price_review_below=2000).search('', parse_query(''))
        self.assertTrue(result.products)
        self.assertTrue(all(p.offers[0].availability == 'price_unverified' for p in result.products))
        self.assertEqual(rank_products(result.products, parse_query('Apple')), [])

    async def test_checkpoint_committed_after_save_resumes_beyond_first_pages(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Database(Path(folder) / 'index.sqlite3')
            checkpoint = Path(folder) / 'queue.json'
            try:
                for _ in range(8):
                    connector = LocalSiteConnector('test', self.seller, self.root + '/',
                                                   CrawlPlan(max_pages=3, request_delay=0), checkpoint_path=checkpoint)
                    await SourceRefreshService([connector], db).refresh('')
                    if '/p/6' in self.requests:
                        break
                self.assertIn('/p/6', self.requests)
                self.assertEqual(self.requests.count('/p/1'), 1)
                self.assertEqual(len(db.read_catalog()[0]), 7)
            finally:
                db.close()

    async def test_redirect_and_compressed_sitemap_use_same_domain_rules(self):
        connector = LocalSiteConnector('test', self.seller, self.root + '/redirect',
                                      CrawlPlan(request_delay=0), start_urls=[self.root + '/redirect', self.root + '/compressed.xml.gz'])
        result = await connector.search('', parse_query(''))
        self.assertIn('/p/2', self.requests)
        self.assertIn('/p/6', self.requests)
        self.assertTrue(result.products)

    async def test_reverification_records_status_without_crawling_navigation(self):
        result = await self.connector().verify_urls([self.root + path for path in ['/redirect', '/missing', '/gone', '/offline', '/blocked-redirect']])
        statuses = {(o.url.removeprefix(self.root), o.status) for o in result.observations}
        self.assertIn(('/missing', 'missing'), statuses)
        self.assertIn(('/gone', 'gone'), statuses)
        self.assertIn(('/offline', 'error'), statuses)
        self.assertIn(('/p/2', 'found'), statuses)
        self.assertNotIn('/sitemap.xml', self.requests)
        self.assertNotIn('/p/3', self.requests)
        self.assertNotIn('/blocked', self.requests)

    async def test_roots_are_revisited_to_find_new_products_during_long_crawl(self):
        with tempfile.TemporaryDirectory() as folder:
            checkpoint = Path(folder) / 'queue.json'
            for _ in range(2):
                connector = LocalSiteConnector('test', self.seller, self.root + '/', CrawlPlan(max_pages=3, request_delay=0), checkpoint_path=checkpoint)
                await connector.search('', parse_query(''))
                connector.commit_checkpoint()
            self.assertEqual(self.requests.count('/'), 2)
            self.assertEqual(self.requests.count('/sitemap.xml'), 2)

    async def test_product_card_links_are_prioritized_over_general_navigation(self):
        for card_class in ['item__image', 'product-title', 'products-preview-description__name']:
            with self.subTest(card_class=card_class):
                self.card_class = card_class
                self.requests.clear()
                connector = LocalSiteConnector('test', self.seller, self.root + '/listing', CrawlPlan(max_pages=3, request_delay=0))
                await connector.search('', parse_query(''))
                self.assertIn('/p/6', self.requests)
                self.assertNotIn('/p/1', self.requests)

    async def test_sitemap_is_not_passed_to_html_product_parser(self):
        def parse(html, *args):
            self.assertNotIn('<urlset', html)
            return parse_structured_products(html, *args)
        with patch('app.sources.external.parse_structured_products', side_effect=parse):
            result = await self.connector().search('', parse_query(''))
        self.assertEqual(len(result.products), 7)

    async def test_failed_database_write_does_not_advance_checkpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            checkpoint = Path(folder) / 'queue.json'
            connector = LocalSiteConnector('test', self.seller, self.root + '/',
                                           CrawlPlan(max_pages=3, request_delay=0), checkpoint_path=checkpoint)
            class FailedDatabase:
                def save_source_result(self, _):
                    raise RuntimeError('disk failure')
            with self.assertRaisesRegex(RuntimeError, 'disk failure'):
                await SourceRefreshService([connector], FailedDatabase()).refresh('')
            self.assertFalse(checkpoint.exists())


class ParserTests(unittest.TestCase):
    def test_full_schema_type_and_nested_offer_rur(self):
        raw = {'@type': 'https://schema.org/Product', 'name': 'Apple USB-C Adapter',
               'offers': {'@type': 'AggregateOffer', 'lowPrice': '1',
                          'offers': [{'price': '2 990', 'priceCurrency': 'RUR', 'availability': 'https://schema.org/InStock'}]}}
        html = '<script type="application/ld+json">' + json.dumps(raw) + '</script>'
        product = parse_structured_products(html, 's', Seller('s', 'Shop', 'City'), 'https://test/p')[0]
        self.assertEqual(product.offers[0].price, 2990)
        self.assertEqual(product.offers[0].currency, 'RUB')
        self.assertEqual(product.brand, 'apple')

    def test_microdata_scopes_do_not_mix_prices_and_originality(self):
        html = '''<div itemscope itemtype="https://schema.org/Product">
          <h1 itemprop="name">Apple USB-C, оригинал</h1>
          <meta itemprop="brand" content="Apple">
          <div itemscope itemprop="offers" itemtype="https://schema.org/Offer">
            <meta itemprop="price" content="3990"><meta itemprop="priceCurrency" content="RUB">
            <link itemprop="url" href="/adapter"><link itemprop="availability" href="https://schema.org/InStock">
          </div>
          <div itemscope itemprop="isRelatedTo" itemtype="https://schema.org/Product">
            <span itemprop="name">Cable</span>
            <div itemscope itemprop="offers" itemtype="https://schema.org/Offer">
              <meta itemprop="price" content="990"><link itemprop="url" href="/cable">
            </div>
          </div>
        </div>'''
        products = parse_structured_products(html, 's', Seller('s', 'Shop', 'City'), 'https://test/adapter')
        offers = {o.url: o for p in products for o in p.offers}
        self.assertEqual(offers['https://test/adapter'].price, 3990)
        self.assertEqual(offers['https://test/adapter'].originality, 'seller_claim')
        self.assertEqual(offers['https://test/cable'].price, 990)

    def test_aggregate_range_without_actual_offer_is_not_a_verified_price(self):
        html = '<script type="application/ld+json">{"@type":"Product","name":"Variants","offers":{"lowPrice":100,"highPrice":1000}}</script>'
        self.assertEqual(parse_structured_products(html, 's', Seller('s','s','s'), 'https://test/p'), [])

    def test_robots_longest_allow_rule_and_end_anchor(self):
        robots = CrawlRobots()
        robots.parse(['User-agent: *', 'Disallow: /*?page=*', 'Allow: /catalog?page=1$'])
        self.assertFalse(robots.can_fetch('AppResearchBot', 'https://test/catalog?page=2'))
        self.assertTrue(robots.can_fetch('AppResearchBot', 'https://test/catalog?page=1'))
        self.assertFalse(robots.can_fetch('AppResearchBot', 'https://test/catalog?page=10'))

    def test_sku_namespaced_and_out_of_stock_preserved(self):
        html = '<script type="application/ld+json">{"@type":"Product","name":"Apple Charger","sku":"1","offers":{"price":123,"availability":"https://schema.org/OutOfStock"}}</script>'
        seller = Seller('s', 's', 's')
        first = parse_jsonld_products(html, 'shop-a', seller, 'https://a.test/p')[0]
        second = parse_jsonld_products(html, 'shop-b', seller, 'https://b.test/p')[0]
        self.assertNotEqual(first.id, second.id)
        self.assertEqual(first.offers[0].availability, 'out_of_stock')
        self.assertEqual(rank_products([first], parse_query('зарядка')), [])


if __name__ == '__main__':
    unittest.main()
