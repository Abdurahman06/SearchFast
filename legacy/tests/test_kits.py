"""Synthetic reference cases, not claims of validation on customer installations."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api import create_app
from app.config import Settings
from app.database import Database
from app.kits import KitRequest, archive_tb, build_kit, estimate_text, match_profile, parse_kit_text
from app.models import Offer, Product, Seller
from app.sources.base import SourceResult


NOW = datetime(2026, 10, 29, 12, tzinfo=timezone.utc)


def fixture():
    specs = {
        'camera': {'poe_standard': '802.3af', 'max_poe_w': 4, 'profiles': ['S']},
        'switch': {'poe_ports': 4, 'uplink_ports': 1, 'poe_standards': ['802.3af'], 'poe_budget_w': 36, 'port_power_w': 30},
        'recorder': {'channels': 8, 'input_mbps': 80, 'max_disk_tb': 8, 'disk_slots': 1, 'disk_interface': 'SATA', 'profiles': ['S']},
        'disk': {'capacity_tb': 2, 'interface': 'SATA'},
        'cable': {'pack_size': 305, 'unit': 'м'},
        'connector': {'pack_size': 10, 'unit': 'шт'},
    }
    facts, products = [], []
    for kind, values in specs.items():
        sku = 'TEST-' + kind.upper()
        facts.append({'kind': kind, 'model': sku, 'facts': values, 'source': 'https://example.org/spec', 'source_name': 'TEST', 'evidence': 'Synthetic test fixture'})
        products.append(Product(kind, 'Test', sku, offers=[Offer(kind + '-a', kind, 'a', 100, 20, 'in_stock', source='store:test', updated_at=NOW.isoformat())]))
    return products, [Seller('a', 'Test A', 'Test city'), Seller('b', 'Test B', 'Test city')], facts


class KitTests(unittest.TestCase):
    def setUp(self):
        self.products, self.sellers, self.facts = fixture()
        self.request = KitRequest(longest_run_m=25)

    def run_kit(self, **changes):
        request = KitRequest(**{**self.request.model_dump(), **changes})
        return build_kit(request, self.products, self.sellers, self.facts, NOW)

    def test_full_bill_counts_boxes_and_reserves(self):
        result = self.run_kit()
        plan = result['plans'][0]
        self.assertTrue(plan['price_complete'])
        # 4 cameras + switch + recorder + HDD + cable box + 2 connector packs.
        self.assertEqual(plan['subtotal'], 1000)
        self.assertEqual(result['calculation']['cable_m'], 92)
        self.assertEqual(result['calculation']['connectors'], 12)
        self.assertAlmostEqual(archive_tb(self.request), 1.45152)
        self.assertEqual(next(l for l in plan['lines'] if l['kind'] == 'connector')['supplied_units'], 20)
        self.assertTrue(any(c['status'] == 'unknown' for c in plan['checks']))
        self.assertNotEqual(plan['status'], 'compatible')

    def test_over_budget_keeps_whole_bill(self):
        result = self.run_kit(budget=900)
        self.assertEqual(result['status'], 'over_budget')
        self.assertEqual(result['plans'][0]['over_budget'], 100)
        self.assertEqual(len(result['plans'][0]['lines']), 6)

    def test_store_limit_changes_optimum_for_same_bill(self):
        # Store A sells everything. B makes two big items cheaper, but is expensive for the rest.
        for p in self.products:
            alternate = deepcopy(p.offers[0])
            alternate.id += '-b'
            alternate.seller_id = 'b'
            alternate.price = 10 if p.id in {'camera', 'disk'} else 500
            p.offers.append(alternate)
        single = self.run_kit(max_stores=1)['plans'][0]
        split = self.run_kit(max_stores=2)['plans'][0]
        self.assertEqual(single['subtotal'], 1000)
        self.assertEqual(split['subtotal'], 550)
        self.assertEqual(len(split['stores']), 2)

    def test_quantity_shortage_does_not_produce_full_plan(self):
        self.products[0].offers[0].quantity = 3
        result = self.run_kit()
        self.assertFalse(result['plans'])
        self.assertIn('IP-камеры 2 Мп / 2.8 мм', result['partial']['missing'])
        self.assertIsNone(result['partial']['within_budget'])

    def test_unknown_quantity_is_visible_not_assumed(self):
        self.products[0].offers[0].quantity = None
        self.assertFalse(self.run_kit()['plans'][0]['quantity_confirmed'])

    def test_no_stale_unavailable_demo_currency_or_future_prices(self):
        cases = [('updated_at', (NOW-timedelta(days=8)).isoformat()),
                 ('updated_at', (NOW+timedelta(days=1)).isoformat()),
                 ('availability', 'preorder'), ('availability', 'out_of_stock'),
                 ('availability', 'removed'), ('is_demo', True), ('currency', 'USD'), ('price', 0)]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                self.products, self.sellers, self.facts = fixture()
                setattr(self.products[0].offers[0], key, value)
                result = self.run_kit()
                self.assertFalse(result['plans'])

    def test_port_shortage_is_rejected(self):
        result = self.run_kit(cameras=5)
        self.assertEqual(result['status'], 'blocked')
        self.assertTrue(any(c['name'].startswith('Порты') for c in result['rejected_checks']))

    def test_poe_overload_and_passive_standard_rejected(self):
        self.facts[0]['facts']['max_poe_w'] = 10
        self.assertEqual(self.run_kit()['status'], 'blocked')
        self.facts[0]['facts']['max_poe_w'] = 4
        self.facts[0]['facts']['poe_standard'] = 'passive-24V'
        self.assertEqual(self.run_kit()['status'], 'blocked')

    def test_unknown_power_cannot_pass_check(self):
        del self.facts[0]['facts']['max_poe_w']
        checks = self.run_kit()['plans'][0]['checks']
        self.assertEqual(next(c for c in checks if c['name'].startswith('Мощность'))['status'], 'unknown')

    def test_archive_does_not_choose_smaller_disk(self):
        result = self.run_kit(archive_days=30)
        self.assertFalse(result['plans'])
        self.assertIn('Диск для записи', result['partial']['missing'])

    def test_existing_unknown_recorder_excluded_from_price_not_verified(self):
        result = self.run_kit(existing_recorder='My unprofiled model')
        plan = result['plans'][0]
        self.assertEqual(plan['subtotal'], 900)
        self.assertFalse(any(l['kind'] == 'recorder' for l in plan['lines']))
        self.assertTrue(any(c['status'] == 'unknown' and c['name'].startswith('Каналы') for c in plan['checks']))

    def test_recorder_disk_capacity_and_protocol_must_fit(self):
        self.facts[2]['facts']['max_disk_tb'] = 1
        self.assertEqual(self.run_kit()['status'], 'blocked')
        self.facts[2]['facts']['max_disk_tb'] = 8
        self.facts[2]['facts']['profiles'] = ['G']
        self.assertEqual(self.run_kit()['status'], 'blocked')

    def test_long_line_rejected_and_unknown_not_passed(self):
        self.assertEqual(self.run_kit(cable_m=140, longest_run_m=110)['status'], 'blocked')
        result = self.run_kit(longest_run_m=None)
        self.assertEqual(next(c for c in result['plans'][0]['checks'] if c['name'].startswith('Длина'))['status'], 'unknown')

    def test_model_suffixes_cannot_borrow_specs(self):
        profile = {'model': 'DHI-NVR1108HS-S3/H'}
        self.assertTrue(match_profile('Dahua DHI-NVR1108HS-S3/H', profile))
        self.assertFalse(match_profile('Dahua DHI-NVR1108HS-8P-S3/H', profile))
        self.assertFalse(match_profile('Dahua DHI-NVR1108HS-S3/H-NEW', profile))
        self.assertFalse(match_profile('Блок питания для DHI-NVR1108HS-S3/H', {**profile, 'kind': 'recorder'}))

    def test_text_parameters_and_unknown_constraints(self):
        result = parse_kit_text('четыре камеры, 80 метров кабеля, самая длинная линия 25 м, архив 7 дней, до 45 тысяч, максимум 2 магазина')
        self.assertEqual(result['fields'], {'cameras': 4, 'cable_m': 80, 'longest_run_m': 25, 'archive_days': 7, 'budget': 45000, 'max_stores': 2})
        self.assertGreater(len(parse_kit_text('2 Wi-Fi камеры на улице')['warnings']), 1)
        self.assertEqual(parse_kit_text('есть регистратор: NVR-TEST')['fields']['existing_recorder'], 'NVR-TEST')

    def test_inconsistent_lengths_validation(self):
        for params in [{'cable_m': 80, 'longest_run_m': 90}, {'cameras': 4, 'cable_m': 200, 'longest_run_m': 25}]:
            with self.assertRaises(ValidationError):
                KitRequest(**params)

    def test_empty_catalog_and_export_keep_unknown_cost(self):
        result = build_kit(self.request, [], self.sellers, self.facts, NOW)
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(len(result['partial']['missing']), 6)
        text = estimate_text(result)
        self.assertIn('Неполная сумма', text)
        self.assertIn('Не найдены:', text)
        self.assertIn('Монтаж', text)


class KitApiTests(unittest.TestCase):
    def test_api_validates_reads_live_catalog_and_exports_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = Settings('', root/'test.sqlite3', 'Test', '', '', 30, (), stores_path=root/'stores.json', demo_mode=False)
            api = create_app(settings=settings)
            products, sellers, facts = fixture()
            # Use the same clock as API for freshness without relying on the calendar date.
            for item in products:
                item.offers[0].updated_at = datetime.now(timezone.utc).isoformat()
            with TestClient(api) as client, patch('app.kits.profiles', return_value=facts):
                self.assertEqual(client.post('/api/kit', json={'cameras': 0}).status_code, 422)
                self.assertEqual(client.post('/api/kit', json={'max_stores': 10}).status_code, 422)
                self.assertEqual(client.post('/api/kit', json={}).json()['status'], 'incomplete')
                db = Database(settings.database_path)
                try:
                    db.save_source_result(SourceResult('store:test', products, sellers))
                    response = client.post('/api/kit', json={'longest_run_m': 25})
                    self.assertEqual(response.status_code, 200)
                    data = response.json()
                    self.assertEqual(data['plans'][0]['subtotal'], 1000)
                    self.assertIn('Сумма позиций: 1000', data['estimate'])
                    self.assertEqual(response.headers['cache-control'], 'no-store')
                    products[0].offers[0].price = 200
                    db.save_source_result(SourceResult('store:test', products, sellers))
                    self.assertEqual(client.post('/api/kit', json={}).json()['plans'][0]['subtotal'], 1400)
                    exported = client.post('/api/kit/export', json={})
                    self.assertIn('attachment;', exported.headers['content-disposition'])
                    self.assertIn('Сумма позиций: 1400', exported.text)
                finally:
                    db.close()
                self.assertEqual(client.get('/kit.html').status_code, 200)
                self.assertEqual(client.post('/api/kit/parse', json={'text': '4 камеры'}).json()['fields']['cameras'], 4)


if __name__ == '__main__':
    unittest.main()
