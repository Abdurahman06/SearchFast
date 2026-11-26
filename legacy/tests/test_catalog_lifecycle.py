import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.database import Database
from app.models import Offer, Product, Seller
from app.refresh_lock import SourceLock
from app.search import parse_query, rank_products
from app.sources.base import PageObservation, SourceResult
from app.sources.external import parse_structured_products


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.temp.name) / 'test.sqlite3')
        self.now = datetime.now(timezone.utc)
        self.url = 'https://shop.test/drill'
        self.product = Product('p', 'Makita', 'Шуруповерт Makita', 'drill', offers=[
            Offer('o', 'p', 's', 5000, availability='in_stock', url=self.url,
                  updated_at=self.now.isoformat(), source='store:test')])
        self.result = SourceResult('store:test', [self.product], [Seller('s', 'Shop', 'City')])
        self.db.save_source_result(self.result)

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def row(self):
        return self.db.connection.execute("SELECT * FROM offers WHERE id='o'").fetchone()

    def observe(self, status, when):
        with self.db.connection:
            self.db._apply_observations('store:test', [PageObservation(self.url, status)], when.isoformat())

    def test_partial_or_empty_crawl_never_removes_unseen_products(self):
        self.db.save_source_result(SourceResult('store:test', warnings=['timeout']))
        self.assertEqual(self.row()['availability'], 'in_stock')
        self.assertEqual(self.row()['updated_at'], self.now.isoformat())

    def test_404_requires_two_checks_six_hours_apart_and_can_recover(self):
        self.observe('missing', self.now)
        self.observe('missing', self.now + timedelta(minutes=30))
        self.assertEqual(self.row()['missing_count'], 1)
        self.assertEqual(self.row()['availability'], 'in_stock')
        self.observe('missing', self.now + timedelta(hours=6))
        self.assertEqual(self.row()['availability'], 'removed')
        products, _ = self.db.read_catalog()
        self.assertEqual(rank_products(products, parse_query('шуруповерт')), [])
        self.db.save_source_result(self.result)
        self.assertEqual(self.row()['availability'], 'in_stock')
        self.assertEqual(self.row()['missing_count'], 0)
        self.assertEqual(self.db.connection.execute("SELECT COUNT(*) FROM offer_events WHERE kind='removed'").fetchone()[0], 1)

    def test_410_removes_immediately_without_erasing_history(self):
        self.observe('gone', self.now)
        self.assertEqual(self.row()['availability'], 'removed')
        self.assertEqual(self.row()['price'], 5000)
        self.assertEqual(self.row()['updated_at'], self.now.isoformat())

    def test_failure_or_changed_markup_does_not_refresh_price_date_or_confirm_removal(self):
        for status in ['error', 'unparsed', 'blocked', 'redirect']:
            with self.subTest(status=status):
                self.observe('missing', self.now)
                self.observe(status, self.now + timedelta(hours=7))
                self.assertEqual(self.row()['availability'], 'in_stock')
                self.assertEqual(self.row()['missing_count'], 0)
                self.assertEqual(self.row()['updated_at'], self.now.isoformat())

    def test_price_and_stock_changes_are_recorded_and_upserts_do_not_duplicate(self):
        self.product.offers[0].price = 4500
        self.product.offers[0].availability = 'out_of_stock'
        self.db.save_source_result(self.result)
        self.db.save_source_result(self.result)
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM offers').fetchone()[0], 1)
        event = self.db.connection.execute('SELECT * FROM offer_events ORDER BY id DESC').fetchone()
        self.assertEqual((event['old_price'], event['new_price'], event['new_availability']), (5000, 4500, 'out_of_stock'))
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM offer_events').fetchone()[0], 2)

    def test_due_checks_include_disappeared_urls_and_removed_items_later(self):
        self.assertEqual(self.db.verification_urls('store:test', now=self.now + timedelta(hours=1)), [])
        self.assertEqual(self.db.verification_urls('store:test', now=self.now + timedelta(hours=7)), [self.url])
        self.observe('gone', self.now)
        self.assertEqual(self.db.verification_urls('store:test', now=self.now + timedelta(hours=7)), [])
        self.assertEqual(self.db.verification_urls('store:test', now=self.now + timedelta(hours=25)), [self.url])

    def test_old_prices_expire_even_if_http_checks_keep_failing(self):
        self.product.offers[0].updated_at = (self.now - timedelta(days=8)).isoformat()
        self.product.offers[0].last_checked_at = self.now.isoformat()
        self.assertEqual(rank_products([self.product], parse_query('шуруповерт')), [])
        self.product.offers[0].updated_at = self.now.isoformat()
        self.assertEqual(len(rank_products([self.product], parse_query('шуруповерт'))), 1)

    def test_offer_changes_and_status_are_atomic(self):
        self.product.offers[0].price = 4000
        self.result.observations = [None]  # Invalid result fails after the price write.
        with self.assertRaises(AttributeError):
            self.db.save_source_result(self.result)
        self.assertEqual(self.row()['price'], 5000)
        self.assertEqual(self.db.connection.execute('SELECT COUNT(*) FROM offer_events').fetchone()[0], 1)

    def test_source_lock_prevents_overlap_and_is_released(self):
        with SourceLock(self.db.path, 'test'):
            with self.assertRaisesRegex(RuntimeError, 'уже обновляется'):
                with SourceLock(self.db.path, 'test'):
                    self.fail('second lock acquired')
        with SourceLock(self.db.path, 'test'):
            pass

    def test_worker_heartbeat_distinguishes_running_stopped_and_dead_process(self):
        self.db.worker_heartbeat('w', 'automatic', 'running')
        self.assertEqual(len(self.db.lifecycle_summary()['workers']), 1)
        self.db.worker_heartbeat('w', 'automatic', 'stopped')
        self.assertEqual(self.db.lifecycle_summary()['workers'], [])
        self.db.worker_heartbeat('w', 'automatic', 'waiting')
        self.db.connection.execute('UPDATE refresh_workers SET heartbeat_at=?', ((self.now-timedelta(minutes=2)).isoformat(),))
        self.db.connection.commit()
        self.assertEqual(self.db.lifecycle_summary()['workers'], [])

    def test_ruble_suffix_on_actual_offer_is_supported_but_range_is_not(self):
        import json
        for raw, expected in [('9802.00P', 9802), ('9 802 ₽', 9802), ('от 9802', None), ('9802-11000', None)]:
            data = {'@type': 'Product', 'name': 'Гидроаккумулятор Wester', 'offers': {'price': raw, 'priceCurrency': 'RUB'}}
            products = parse_structured_products('<script type="application/ld+json">'+json.dumps(data)+'</script>', 's', Seller('s', 'Shop', 'City'), self.url)
            self.assertEqual(products[0].offers[0].price if products else None, expected)


if __name__ == '__main__':
    unittest.main()
