import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Settings
from app.database import Database
from app.models import Offer, Product, Seller
from app.search import parse_query, product_category, rank_products
from app.sources.base import SourceResult


def item(identity, title, category='other', price=1000, description='', specs=None):
    return Product(identity, '', title, category, description=description, specs=specs or {},
                   offers=[Offer(identity, identity, 's', price, availability='in_stock',
                                 source='store:test', updated_at=datetime.now(timezone.utc).isoformat())])


class ProductTypeSearchTests(unittest.TestCase):
    def setUp(self):
        # These are the old stored categories: fixes must work without recrawling.
        self.products = [
            item('hammer', 'Молоток Stanley слесарный 400 гр.', 'hand_tool'),
            item('driver', 'Крестовая отвёртка Deli PH0', 'hand_tool', 100),
            item('pliers', 'Пассатижи Deli', 'hand_tool', 150),
            item('demolition', 'Отбойный молоток Ресанта ОМ-1800Э', 'hand_tool'),
            item('headset', 'Bluetooth-гарнитура Defender FreeMotion B690'),
            item('airpods', 'Apple AirPods 4', price=10000),
            item('buds', 'Samsung Galaxy Buds 3'),
            item('ipad', 'Apple iPad 10 64GB', 'tablet', 200,
                 description='Подключайте наушники, клавиатуру и другие аксессуары.',
                 specs={'разъемы': 'выход для наушников'}),
            item('case', 'Чехол для Apple AirPods 4', 'accessory', 300),
            item('earpads', 'Амбушюры для наушников', 'other', 100),
            item('cable', 'Кабель для наушников', 'cable', 100),
        ]

    def ids(self, query, products=None):
        return {r.product.id for r in rank_products(self.products if products is None else products,
                                                    parse_query(query), limit=50)}

    def test_hammer_does_not_match_cheaper_screwdrivers_or_other_tools(self):
        for query in ['молоток', 'молотки', 'найди молоток до 2000 рублей']:
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), {'hammer'})
        self.assertEqual(self.ids('отвертка'), {'driver'})
        self.assertEqual(self.ids('пассатижи'), {'pliers'})
        self.assertEqual(self.ids('отбойный молоток'), {'demolition'})
        self.assertEqual(self.ids('молоток до 500 рублей'), set())

    def test_headphones_include_named_families_but_exclude_compatible_devices(self):
        for query in ['наушники', 'гарнитура', 'headphones']:
            with self.subTest(query=query):
                self.assertEqual(self.ids(query), {'headset', 'airpods', 'buds'})
        self.assertEqual(self.ids('AirPods'), {'airpods'})
        self.assertEqual(self.ids('Galaxy Buds'), {'buds'})

    def test_unknown_product_type_must_match_title_not_description_or_specs(self):
        shovel = item('shovel', 'Лопата совковая')
        mower = item('mower', 'Газонокосилка', description='Для сада также пригодится лопата.',
                     specs={'комплект': 'лопата'})
        self.assertEqual(self.ids('лопата', [mower, shovel]), {'shovel'})
        self.assertEqual(self.ids('лопата', [mower]), set())

    def test_model_name_in_advertising_does_not_match_a_different_model(self):
        right = item('right', 'Наушники Sony WH1000XM5')
        wrong = item('wrong', 'Наушники Sony WH1000XM4', description='Сравните с WH1000XM5')
        self.assertEqual(self.ids('наушники WH1000XM5', [wrong, right]), {'right'})

    def test_accessory_query_preserves_the_specific_noun(self):
        products = [item('case', 'Чехол для наушников'),
                    item('pads', 'Амбушюры для наушников'),
                    item('keyboard', 'Клавиатура для iPad')]
        self.assertEqual(self.ids('чехол для наушников', products), {'case'})
        self.assertEqual(self.ids('клавиатура', products), {'keyboard'})

    def test_requested_item_takes_precedence_over_compatible_device_and_adjective(self):
        self.assertEqual(parse_query('наушники для ноутбука').category, 'headphones')
        self.assertEqual(parse_query('чехол для наушников').category, 'accessory')
        self.assertEqual(product_category('Аккумуляторный шуруповерт Makita'), 'drill')
        self.assertEqual(product_category('Насадка для аккумуляторного шуруповерта'), 'accessory')

    def test_broad_hand_tool_request_still_includes_specific_manual_tools(self):
        self.assertEqual(self.ids('ручной инструмент'), {'hammer', 'driver', 'pliers'})

    def test_live_api_filters_existing_sqlite_rows_without_reindexing(self):
        with tempfile.TemporaryDirectory() as folder:
            settings = Settings('', Path(folder)/'db.sqlite3', 'City', '', '', 30, (),
                                stores_path=Path(folder)/'stores.json', demo_mode=False)
            db = Database(settings.database_path)
            db.save_source_result(SourceResult('store:test', self.products, [Seller('s', 'Shop', 'City')]))
            db.close()
            with TestClient(create_app(settings=settings)) as client:
                for query, expected in [('молоток', {'hammer'}),
                                        ('наушники', {'headset', 'airpods', 'buds'})]:
                    data = client.get('/api/search', params={'q': query}).json()
                    self.assertEqual({r['product']['id'] for r in data['results']}, expected)


if __name__ == '__main__':
    unittest.main()
