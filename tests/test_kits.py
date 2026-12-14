"""Подбор системы под объект: разбор запроса, расчёты и правила совместимости между категориями."""

import unittest
from datetime import datetime, timezone

from searchfast.analogs import Item, Offer
from searchfast.kits import KitRequest, archive_tb, build_kit, parse_kit, stream_mbps

NOW = datetime.now(timezone.utc)


def it(pid, cat, title, price, supplier="А", **attrs):
    return pid, Item(f"p{pid}", cat, title, attrs, offers=[Offer(supplier, price, checked_at=NOW, stock_status="in_stock")])


def catalog(**over):
    rows = [
        it(1, "cctv.ip_camera", "Камера 4 Мп уличная PoE", 4000, resolution_mp=4.0, ip_rating="ip67",
           poe_standard=("802.3af",), video_codec=("h265",), power_consumption=6.0),
        it(2, "cctv.ip_camera", "Камера 4 Мп Wi-Fi", 2000, resolution_mp=4.0, ip_rating="ip66"),
        it(3, "cctv.ip_camera", "Камера 2 Мп", 1500, resolution_mp=2.0, ip_rating="ip67", poe_standard=("802.3af",)),
        it(10, "cctv.nvr", "NVR 8 каналов, 8 PoE, 1 HDD", 9000, channels=8.0, incoming_bitrate=80.0, hdd_bays=1.0,
           hdd_max_capacity=10000.0, poe_ports=8.0),
        it(11, "cctv.nvr", "NVR 16 каналов, 2 HDD", 12000, channels=16.0, incoming_bitrate=160.0, hdd_bays=2.0,
           hdd_max_capacity=16000.0),
        it(20, "net.switch", "PoE-коммутатор 16 портов 250 Вт", 15000, poe_ports=16.0, poe_budget=250.0,
           ports_rj45=18.0, port_speed_max=1000.0),
        it(21, "net.switch", "PoE-коммутатор 16 портов 60 Вт", 7000, poe_ports=16.0, poe_budget=60.0, ports_rj45=18.0),
        it(30, "storage.hdd", "Диск 4 ТБ Purple", 9000, capacity=4000.0, surveillance_class=True, disk_form="3.5"),
        it(31, "storage.hdd", "Диск 8 ТБ Purple", 16000, capacity=8000.0, surveillance_class=True, disk_form="3.5"),
        it(32, "storage.hdd", "Диск 8 ТБ для ПК", 9000, capacity=8000.0, surveillance_class=False, disk_form="3.5"),
        it(40, "cable.twisted_pair", "Витая пара CCA 305 м", 3000, conductor="cca", pack_length=305.0),
        it(41, "cable.twisted_pair", "Витая пара медь 305 м", 9000, conductor="cu", pack_length=305.0),
    ]
    d = dict(rows)
    d.update(over)
    return d


class ParseTest(unittest.TestCase):
    def test_phrase(self):
        r, seen = parse_kit("видеонаблюдение на 8 уличных камер, 4 Мп, запись 30 дней, трасса 25 м, бюджет 100 тысяч")
        self.assertEqual((r.cameras, r.outdoor, r.resolution, r.days, r.trace_m, r.budget),
                         (8, True, 4.0, 30, 25.0, 100000.0))
        self.assertIn("уличные", seen)

    def test_indoor_and_short_budget(self):
        r, _ = parse_kit("4 камеры в офис 2мп архив 14 суток бюджет 40к")
        self.assertEqual((r.cameras, r.outdoor, r.resolution, r.days, r.budget), (4, False, 2.0, 14, 40000.0))


class CalcTest(unittest.TestCase):
    def test_stream_and_archive(self):
        self.assertEqual(stream_mbps(4, ("h265",)), 4.0)
        self.assertAlmostEqual(stream_mbps(4, ("h264",)), 6.8)
        # 8 камер × 4 Мбит/с × 30 дней = 10,37 ТБ, +10 % запаса
        self.assertAlmostEqual(archive_tb(32, 30), 32 * 86400 * 30 / 8 / 1e6 * 1.1)


def status(kit, name):
    return next(c["status"] for c in kit["checks"] if c["name"] == name)


class BuildTest(unittest.TestCase):
    def test_small_kit_uses_nvr_poe(self):
        k = build_kit(catalog(), KitRequest(cameras=4, outdoor=True, resolution=4, days=14))
        roles = {l["role"]: l for l in k["items"]}
        self.assertEqual(roles["camera"]["id"], 1, "Wi-Fi-камера без PoE не берётся")
        self.assertNotIn("switch", roles, "у регистратора 8 PoE-портов — коммутатор не нужен")
        self.assertEqual(roles["cable"]["id"], 41, "для PoE — только медь, CCA не берётся")
        self.assertEqual(k["summary"]["fail"], 0)

    def test_big_kit_adds_switch_with_enough_poe_budget(self):
        k = build_kit(catalog(), KitRequest(cameras=12, outdoor=True, resolution=4, days=14))
        roles = {l["role"]: l for l in k["items"]}
        self.assertEqual(roles["nvr"]["id"], 11)
        self.assertEqual(roles["switch"]["id"], 20, "коммутатор на 60 Вт не тянет 12 камер (86 Вт с запасом)")
        self.assertEqual(status(k, "Бюджет PoE"), "ok")
        self.assertEqual(status(k, "Uplink к регистратору"), "ok")

    def test_disks_fill_bays(self):
        # 12 камер × 4 Мбит/с × 30 дней ≈ 17,1 ТБ → 16-канальный NVR с 2 отсеками не вмещает (2 × 8 ТБ)
        k = build_kit(catalog(), KitRequest(cameras=12, outdoor=True, resolution=4, days=30))
        self.assertEqual(status(k, "Регистратор и архив"), "fail")
        k = build_kit(catalog(), KitRequest(cameras=12, outdoor=True, resolution=4, days=25))
        hdd = next(l for l in k["items"] if l["role"] == "hdd")
        self.assertEqual((hdd["id"], hdd["qty"]), (31, 2), "2 × 8 ТБ для видеонаблюдения, а не диск для ПК")

    def test_resolution_requirement(self):
        k = build_kit(catalog(), KitRequest(cameras=2, resolution=5))
        self.assertEqual(k["items"], [])
        self.assertEqual(status(k, "Камеры"), "fail")

    def test_budget(self):
        k = build_kit(catalog(), KitRequest(cameras=4, resolution=4, days=14, budget=10000))
        self.assertEqual(status(k, "Бюджет"), "fail")

    def test_fixed_choice_is_respected(self):
        k = build_kit(catalog(), KitRequest(cameras=4, resolution=2, days=7, fixed={"camera": 3}))
        self.assertEqual(next(l for l in k["items"] if l["role"] == "camera")["id"], 3)

    def test_one_shop(self):
        cat = catalog()
        cat[41].offers.append(Offer("Б", 8000, checked_at=NOW, stock_status="in_stock"))
        k = build_kit(cat, KitRequest(cameras=4, resolution=4, days=7, one_shop=True))
        self.assertEqual(k["shops"], ["А"], "всё есть в магазине А — берём там, даже если кабель в Б дешевле")


class ExportTest(unittest.TestCase):
    def test_xlsx(self):
        from io import BytesIO
        from openpyxl import load_workbook
        from searchfast.kit_export import kit_xlsx
        k = build_kit(catalog(), KitRequest(cameras=4, resolution=4, days=14))
        wb = load_workbook(BytesIO(kit_xlsx(k)))
        self.assertEqual(wb.sheetnames, ["Смета", "Проверки"])
        self.assertIn("4 камеры", wb["Смета"]["A1"].value)


if __name__ == "__main__":
    unittest.main()
