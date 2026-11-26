import unittest
from pathlib import Path

from searchfast.analogs import COMPATIBLE, find_analogs
from searchfast.ingest import FeedConfig, load_feeds, merge_by_mpn, parse_price, parse_stock

DEMO = Path(__file__).resolve().parent.parent / "data" / "demo" / "feeds.json"


class ParseTest(unittest.TestCase):
    def test_price(self):
        self.assertEqual(parse_price("4 200,00"), 4200.0)
        self.assertEqual(parse_price("1 100 ₽"), 1100.0)
        self.assertEqual(parse_price("950.5"), 950.5)
        self.assertEqual(parse_price("12,345.50"), 12345.5)
        self.assertIsNone(parse_price("по запросу"))

    def test_stock(self):
        self.assertEqual(parse_stock("0"), ("out_of_stock", 0))
        self.assertEqual(parse_stock("5"), ("in_stock", 5))
        self.assertEqual(parse_stock("2"), ("low", 2))
        self.assertEqual(parse_stock(">10"), ("in_stock", None))
        self.assertEqual(parse_stock("под заказ"), ("on_order", None))
        self.assertEqual(parse_stock(""), ("unknown", None))

    def test_config_requires_mapping(self):
        with self.assertRaises(ValueError):
            FeedConfig.from_dict({"supplier": "X", "path": "x.csv", "columns": {"sku": "a"}})


class DemoFeedsTest(unittest.TestCase):
    def test_load_merge_and_find(self):
        items, mpns = load_feeds(DEMO)
        self.assertEqual(len(items), 10)
        merged, report = merge_by_mpn(items, mpns)
        self.assertEqual(len(merged), 9)            # F2-LX20-CS есть у обоих поставщиков
        self.assertEqual(report.conflicts, {})
        f2 = next(i for i in merged if i.id == "mpn:F2LX20CS")
        self.assertEqual({o.supplier for o in f2.offers}, {"Поставщик А", "Поставщик Б"})

        orig = next(i for i in merged if mpns.get(i.id) == "ABRSFPLX20")
        ranking, incompatible = find_analogs(orig, [i for i in merged if i.category == "net.sfp"],
                                             include_incompatible=True)
        self.assertEqual(len(incompatible), 3)
        compatible = [v.item.brand for v in ranking.verdicts if v.status == COMPATIBLE]
        self.assertNotIn("Noname", compatible)     # прошивка не указана → только «уточнить»


if __name__ == "__main__":
    unittest.main()
