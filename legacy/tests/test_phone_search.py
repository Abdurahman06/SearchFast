import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from app.api import create_app
from app.config import Settings
from app.database import Database
from app.models import Product, Offer, Seller
from app.normalization import memory_specs, normalize
from app.search import parse_query, rank_products
from app.sources.base import SourceResult
from app.sources.external import parse_structured_products


def phone(identity, title, price=120000, **kwargs):
    return Product(identity, 'Apple', title, 'other', offers=[Offer(identity, identity, 's', price,
        availability='in_stock', source='store:test', updated_at=datetime.now(timezone.utc).isoformat(), **kwargs)])


class PhoneSearchTests(unittest.TestCase):
    def setUp(self):
        self.correct = phone('right', 'Apple iPhone 17 Pro Max 512GB Deep Blue')
        self.products = [self.correct,
            phone('capacity', 'Apple iPhone 17 Pro Max 256GB Deep Blue', 95000),
            phone('larger', 'Apple iPhone 17 Pro Max 1TB Deep Blue', 140000),
            phone('variant', 'Apple iPhone 17 Pro 512GB Deep Blue', 100000),
            phone('generation', 'Apple iPhone 16 Pro Max 512GB Deep Blue', 90000),
            phone('case', 'Чехол для Apple iPhone 17 Pro Max 512GB', 1000)]

    def test_screenshot_query_treats_512_as_exact_storage_not_ram(self):
        criteria = parse_query('айфон 17 про макс 512 гб')
        self.assertEqual(criteria.category, 'smartphone')
        self.assertIsNone(criteria.min_ram_gb)
        self.assertEqual(criteria.attributes['storage_gb'], 512)
        self.assertEqual(criteria.model_identifier, 'iphone 17 pro max')
        self.assertEqual([r.product.id for r in rank_products(self.products, criteria)], ['right'])

    def test_russian_english_and_attached_units_find_the_same_offer(self):
        for query in ['айфон 17 про макс 512 гб', 'iPhone 17 Pro Max 512GB',
                      'айфон17 промакс 512гб', 'iphone17promax 512gb', 'Apple iPhone 17 Pro-Max 512 ГБ',
                      'айфон 17 про макс 512 гигабайт', 'айфон 17 про макс 512 гигабайтов']:
            with self.subTest(query=query):
                self.assertEqual([r.product.id for r in rank_products(self.products, parse_query(query))], ['right'])

    def test_model_cannot_be_satisfied_by_marketing_description(self):
        self.products[4].description = 'Сравните с новым iPhone 17 Pro Max 512GB'
        self.assertEqual([r.product.id for r in rank_products(self.products, parse_query('iphone 17 pro max 512GB'))], ['right'])

    def test_explicit_minimum_capacity_can_include_larger_but_never_smaller(self):
        matches = rank_products(self.products, parse_query('айфон 17 про макс от 512 гб'))
        self.assertEqual({r.product.id for r in matches}, {'right', 'larger'})

    def test_budget_and_stock_constraints_are_preserved(self):
        self.assertEqual(rank_products(self.products, parse_query('айфон 17 про макс 512 гб до 100000')), [])
        self.correct.offers[0].availability = 'out_of_stock'
        self.assertEqual(rank_products(self.products, parse_query('айфон 17 про макс 512 гб')), [])

    def test_generic_iphone_query_keeps_family_and_excludes_accessories(self):
        other = phone('other', 'Samsung Galaxy S25 512GB', 80000)
        matches = rank_products([self.correct, self.products[-1], other], parse_query('айфон'))
        self.assertEqual([r.product.id for r in matches], ['right'])

    def test_phone_ram_storage_pair_and_explicit_ram_are_distinct(self):
        product = phone('pair', 'Смартфон Xiaomi Redmi Note 14 8/256GB', 25000)
        criteria = parse_query('redmi note 14 8/256 гб')
        self.assertEqual(criteria.min_ram_gb, 8)
        self.assertEqual(criteria.attributes['storage_gb'], 256)
        self.assertTrue(rank_products([product], criteria))
        criteria = parse_query('смартфон 8 гб ОЗУ 256 гб')
        self.assertEqual(criteria.min_ram_gb, 8)
        self.assertEqual(criteria.attributes['storage_gb'], 256)

    def test_generic_capacity_is_not_assumed_to_be_ram_and_ssd_title_is_supported(self):
        self.assertIsNone(parse_query('Apple 512GB').min_ram_gb)
        ssd = phone('ssd', 'Накопитель SSD Samsung 990 EVO 1TB', 9000)
        ssd.brand = 'Samsung'
        self.assertTrue(rank_products([ssd], parse_query('SSD Samsung 1 ТБ до 10000')))
        self.assertEqual(normalize('512GB'), normalize('512 ГБ'))
        self.assertEqual(memory_specs('Смартфон 8GB RAM 256GB', 'smartphone'), {'ram_gb': 8, 'storage_gb': 256})

    def test_new_ingestion_saves_storage_and_legacy_rows_work_without_reindexing(self):
        data = {'@type': 'Product', 'name': self.correct.model, 'offers': {'price': 120000}}
        parsed = parse_structured_products('<script type="application/ld+json">'+json.dumps(data)+'</script>',
                                           'store:test', Seller('s','Shop','City'), 'https://shop.test/phone')
        self.assertEqual(parsed[0].specs['storage_gb'], 512)
        import hashlib
        old_key = 'apple iphone 17 pro max 512gb deep blue'
        self.assertEqual(parsed[0].id, 'store:test:' + hashlib.sha256(old_key.encode()).hexdigest()[:20])
        self.assertEqual(self.correct.specs, {})
        self.assertTrue(rank_products([self.correct], parse_query('айфон 17 про макс 512 гб')))

    def test_api_returns_screenshot_query_from_existing_sqlite_rows(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Settings('', Path(folder)/'db.sqlite3', 'City', '', '', 30, (),
                                stores_path=Path(folder)/'stores.json', demo_mode=False)
            db = Database(settings.database_path)
            db.save_source_result(SourceResult('store:test', self.products, [Seller('s','Shop','City')]))
            db.close()
            with TestClient(create_app(settings=settings)) as client:
                result = client.get('/api/search', params={'q':'айфон 17 про макс 512 гб'}).json()
                self.assertEqual([r['product']['id'] for r in result['results']], ['right'])


if __name__ == '__main__':
    unittest.main()
