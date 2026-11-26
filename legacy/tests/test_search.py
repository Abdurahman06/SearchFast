import unittest
import asyncio

from app.catalog import CatalogRepository
from app.matching import product_identity_score
from app.models import Product
from app.search import parse_query, rank_products
from app.sources.base import SourceResult
from app.sources.coordinator import SearchCoordinator
from app.sources.external import parse_jsonld_products


class SearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = CatalogRepository("data/products.json")

    def test_parse_budget_and_ram(self):
        criteria = parse_query("до 90 тысяч, 16 ГБ оперативной памяти для учебы")
        self.assertEqual(criteria.max_price, 90000)
        self.assertEqual(criteria.min_ram_gb, 16)
        self.assertEqual(criteria.use_case, "учеба")

    def test_parse_storage_terabytes(self):
        criteria = parse_query("SSD от 1 ТБ")
        self.assertEqual(criteria.min_storage_gb, 1000)
        self.assertIsNone(criteria.min_price)

    def test_rank_respects_hard_constraints(self):
        criteria = parse_query("до 70 тысяч для учебы")
        results = rank_products(self.catalog.all(), criteria)
        self.assertTrue(results)
        self.assertEqual(results[0].product.id, "lp-001")

    def test_budget_is_strict_and_does_not_return_wrong_products(self):
        criteria = parse_query("до 20 тысяч")
        results = rank_products(self.catalog.all(), criteria)
        self.assertEqual(results, [])

    def test_switch_query_extracts_category_and_network_specs(self):
        criteria = parse_query("коммутатор на 8 портов 1 Гбит/с до 5000 рублей в Симферополе")
        self.assertEqual(criteria.category, "switch")
        self.assertEqual(criteria.attributes["ports"], 8)
        self.assertEqual(criteria.attributes["speed_mbps"], 1000)
        self.assertEqual(criteria.city, "симферопол")

    def test_generic_catalog_finds_ssd_and_cable(self):
        catalog = CatalogRepository("data/catalog.json")
        ssd = rank_products(catalog.all(), parse_query("SSD Samsung 1 ТБ до 10000 рублей"), sellers=catalog.sellers())
        cable = rank_products(catalog.all(), parse_query("20 метров витой пары cat6"), sellers=catalog.sellers())
        self.assertEqual(ssd[0].product.id, "ssd-001")
        self.assertEqual(cable[0].product.id, "cab-001")

    def test_original_apple_usb_c_charger_query(self):
        catalog = CatalogRepository("data/catalog.json")
        results = rank_products(catalog.all(), parse_query("оригинальный Apple блокчок USB-C"), sellers=catalog.sellers())
        self.assertTrue(results)
        self.assertEqual(results[0].product.id, "chg-001")

    def test_matching_detects_same_model_with_different_spelling(self):
        left = Product("a", "Samsung", "990 EVO 1TB", "ssd", specs={"capacity_gb": 1000})
        right = Product("b", "Samsung", "990 EVO 1000GB", "ssd", specs={"capacity_gb": 1000})
        self.assertGreaterEqual(product_identity_score(left, right), 0.75)

    def test_jsonld_product_is_normalized_as_offer(self):
        html = '<script type="application/ld+json">{"@type":"Product","name":"USB-C зарядка Apple","brand":{"name":"Apple"},"offers":{"price":"2490","availability":"https://schema.org/InStock"}}</script>'
        products = parse_jsonld_products(html, "local-site:test", __import__('app.models', fromlist=['Seller']).Seller('s', 'Shop', 'Симферополь'), 'https://shop.test/p/1')
        self.assertEqual(products[0].brand, "Apple")
        self.assertEqual(products[0].offers[0].price, 2490)

    def test_coordinator_caches_and_keeps_source_failures_isolated(self):
        class Good:
            name = 'good'
            async def search(self, query, criteria):
                return SourceResult('good', self.catalog.all(), self.catalog.sellers())
        class Bad:
            name = 'bad'
            async def search(self, query, criteria):
                raise RuntimeError('offline')
        good = Good(); good.catalog = CatalogRepository('data/catalog.json')
        coordinator = SearchCoordinator([good, Bad()], cache_ttl_seconds=60)
        first = asyncio.run(coordinator.search('SSD Samsung 1 ТБ', parse_query('SSD Samsung 1 ТБ'), limit=2))
        second = asyncio.run(coordinator.search('SSD Samsung 1 ТБ', parse_query('SSD Samsung 1 ТБ'), limit=2))
        self.assertTrue(first.results)
        self.assertTrue(any(not source.ok for source in first.sources))
        self.assertTrue(second.cached)


if __name__ == "__main__":
    unittest.main()
