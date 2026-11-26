"""Тесты синхронизации на настоящем PostgreSQL (встроенный pgserver).
Пропускаются, если пакеты слоя БД не установлены (запуск из .venv)."""

import shutil
import tempfile
import unittest
from pathlib import Path

try:
    from searchfast.db import connect, init_db, load_feed_config, load_items, sync_feed
    HAVE_DB = True
except ImportError:  # psycopg / pgserver не установлены
    HAVE_DB = False

DEMO = Path(__file__).resolve().parent.parent / "data" / "demo"


@unittest.skipUnless(HAVE_DB, "нет psycopg/pgserver — запустите из .venv")
class SyncTest(unittest.TestCase):
    def setUp(self):
        self.conn = connect("searchfast_test")
        init_db(self.conn, reset=True)

    def tearDown(self):
        self.conn.close()

    def sync(self, config):
        feeds, tiers = load_feed_config(config)
        return [sync_feed(self.conn, f, tiers) for f in feeds]

    def offer(self, sku):
        return self.conn.execute(
            "SELECT o.price, o.stock_status, o.is_active FROM offer o JOIN supplier_item si "
            "ON si.id = o.supplier_item_id WHERE si.supplier_sku = %s", (sku,)).fetchone()

    def test_initial_load(self):
        a, b = self.sync(DEMO / "feeds.json")
        self.assertEqual((a.rows_new, b.rows_new), (5, 5))
        products = self.conn.execute("SELECT count(*) FROM product").fetchone()[0]
        self.assertEqual(products, 9)          # F2-LX20-CS у двух поставщиков → один товар
        tier = self.conn.execute("SELECT tier FROM brand WHERE name = 'Фабрика-1'").fetchone()[0]
        self.assertEqual(tier, "factory")

    def test_same_file_is_skipped(self):
        self.sync(DEMO / "feeds.json")
        a, b = self.sync(DEMO / "feeds.json")
        self.assertEqual((a.status, b.status), ("skipped", "skipped"))

    def test_day2_updates(self):
        self.sync(DEMO / "feeds.json")
        a, b = self.sync(DEMO / "feeds_day2.json")
        self.assertEqual((a.rows_new, a.rows_changed, a.rows_removed), (1, 2, 1))
        self.assertEqual(a.price_changes, [("A-1002", 1100.0, 1250.0)])
        self.assertEqual(a.removed_skus, ["A-1004"])
        self.assertEqual(b.status, "skipped")
        self.assertEqual(self.offer("A-1004")[2], False)
        self.assertEqual(self.offer("A-1003")[1], "out_of_stock")
        hist = self.conn.execute(
            "SELECT h.price FROM offer_history h JOIN offer o ON o.id = h.offer_id JOIN supplier_item si "
            "ON si.id = o.supplier_item_id WHERE si.supplier_sku = 'A-1002' ORDER BY h.id").fetchall()
        self.assertEqual([float(p) for (p,) in hist], [1100.0, 1250.0])

    def test_truncated_file_does_not_remove(self):
        self.sync(DEMO / "feeds.json")
        tmp = Path(tempfile.mkdtemp())
        try:
            lines = (DEMO / "supplier_a.csv").read_text(encoding="utf-8").splitlines()
            (tmp / "supplier_a.csv").write_text("\n".join(lines[:2]) + "\n", encoding="utf-8")
            shutil.copy(DEMO / "supplier_b.json", tmp / "supplier_b.json")
            shutil.copy(DEMO / "feeds.json", tmp / "feeds.json")
            a, _ = self.sync(tmp / "feeds.json")
        finally:
            shutil.rmtree(tmp)
        self.assertEqual(a.rows_removed, 0)
        self.assertIn("неполный прайс", a.warning)
        self.assertTrue(self.offer("A-1004")[2])

    def test_product_attributes_merged_and_loaded(self):
        self.sync(DEMO / "feeds.json")
        items, mpns = load_items(self.conn, "net.sfp")
        f2 = next(i for i in items if mpns[i.id] == "F2LX20CS")
        self.assertEqual(len(f2.offers), 2)
        self.assertEqual(f2.attrs["wavelength_tx"], 1310.0)
        self.assertEqual(f2.attrs["vendor_coding"], "cisco")
        n = self.conn.execute("SELECT sources_count FROM product_attribute pa JOIN attribute a "
                              "ON a.id = pa.attribute_id JOIN product p ON p.id = pa.product_id "
                              "WHERE p.mpn_norm = 'F2LX20CS' AND a.code = 'reach'").fetchone()[0]
        self.assertEqual(n, 2)                 # дальность подтверждена обоими поставщиками


if __name__ == "__main__":
    unittest.main()
