"""Расширение каталога: Wi-Fi, аналоговое видеонаблюдение, PoE-устройства, медиаконвертеры, блоки питания."""

import unittest

from searchfast.analogs import COMPATIBLE, INCOMPATIBLE, NEEDS_CHECK, Item, check_compat
from searchfast.classify import classify
from searchfast.dictionary import validate_dictionary
from searchfast.extract_rules import as_dict, extract
from searchfast.search import in_domain, understand_query


def x(cat, text):
    return as_dict(extract(text, cat))


class DictionaryTest(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(validate_dictionary(), [])


class ClassifyTest(unittest.TestCase):
    CASES = [
        ("Wi-Fi Роутер TP-Link TL-WR940N", "net.wifi"),
        ("Точка доступа Ubiquiti UniFi U6 Lite", "net.wifi"),
        ("Кронштейн для роутера", None),
        ("USB Wi-Fi адаптер TP-Link", None),
        ("AHD видеокамера уличная 4 в 1 PX-AHD-BH30", "cctv.analog_camera"),
        ("Уличная купольная HDCVI-видеокамера", "cctv.analog_camera"),
        ("IP-камера Dahua DH-IPC-HFW", "cctv.ip_camera"),
        ("PAL видеокамера заднего вида SHO-ME", None),
        ("8-канальный гибридный видеорегистратор HiWatch", "cctv.dvr"),
        ("IP видеорегистратор 16-канальный Dahua", "cctv.nvr"),
        ("Видеорегистратор автомобильный 2-камерный", None),
        ("PoE-инжектор TP-Link TL-POE150S", "net.poe"),
        ("Удлинитель PoE iFLOW", "net.poe"),
        ("Коммутатор PoE 8 портов", "net.switch"),
        ("Медиаконвертер 10/100 SC", "net.media_converter"),
        ("Блок питания 12В 2А для камер", "power.psu"),
        ("Блок питания ATX 600W", None),
        ("Видеорегистратор 4 канала блок питания в комплекте", "cctv.nvr"),
    ]

    def test_cases(self):
        for title, expected in self.CASES:
            with self.subTest(title=title):
                self.assertEqual(classify(title), expected)


class ExtractTest(unittest.TestCase):
    def test_wifi_router(self):
        d = x("net.wifi", "Wi-Fi роутер TP-Link Archer AX23 AX1800 двухдиапазонный, 4 порта LAN 10/100/1000")
        self.assertEqual((d["wifi_role"], d["wifi_standard"], d["wifi_speed"]), ("router", "wifi6", 1800.0))
        self.assertEqual(set(d["wifi_bands"]), {"band24", "band5"})
        self.assertEqual(d["port_speed_max"], 1000.0)

    def test_wifi_role_from_title_not_description(self):
        d = x("net.wifi", "Wi-Fi роутер Keenetic Air. Интернет-центр с Mesh Wi-Fi 5 AC1200, режим роутер/ретранслятор")
        self.assertEqual(d["wifi_role"], "router")

    def test_wifi_6_is_not_6ghz(self):
        d = x("net.wifi", "Точка доступа Ubiquiti U6 Lite Wi-Fi 6, 2.4 ГГц и 5 ГГц, питание PoE 802.3af")
        self.assertEqual(set(d["wifi_bands"]), {"band24", "band5"})
        self.assertTrue(d["poe_powered"])

    def test_lte(self):
        self.assertTrue(x("net.wifi", "4G Wi-Fi роутер Tenda 4G06 N300 со слотом SIM-карты")["lte_modem"])

    def test_analog_camera_4in1(self):
        d = x("cctv.analog_camera", "AHD видеокамера уличная 4 в 1, 2Мп, 1080P, f=3.6мм")
        self.assertEqual(set(d["analog_format"]), {"ahd", "tvi", "cvi", "cvbs"})
        self.assertEqual((d["resolution_mp"], d["focal_length"]), (2.0, 0.0036))

    def test_dvr(self):
        d = x("cctv.dvr", "8-канальный гибридный видеорегистратор HiWatch, 5Мп, 1 SATA до 10 ТБ, AHD/TVI/CVI")
        self.assertEqual((d["channels"], d["hdd_bays"], d["resolution_mp"]), (8.0, 1.0, 5.0))

    def test_poe_injector_power_from_standard(self):
        d = x("net.poe", "PoE-инжектор 802.3at, гигабитный")
        self.assertEqual((d["poe_device"], d["poe_out_power"]), ("injector", 30.0))

    def test_media_converter_codes(self):
        d = x("net.media_converter", "Медиаконвертер D-Link DMC-G20SC-BXD/A1A")
        self.assertEqual((d["data_rate"], d["connector"], d["reach"], d["bidi"]), (1000.0, "sc", 20000.0, True))
        d = x("net.media_converter", "TP-Link MC112CS Медиаконвертер 10/100M RJ45 to 100M single-mode WDM")
        self.assertEqual((d["data_rate"], d["fiber_mode"]), (100.0, "sm"))
        self.assertNotIn("reach", d, "«100M» — скорость, а не 100 метров")
        self.assertNotIn("connector", d, "медный порт RJ-45 — не оптический разъём")

    def test_psu(self):
        d = x("power.psu", "Блок питания 12В 5А, 4 канала, под АКБ")
        self.assertEqual((d["supply_voltage"], d["output_current"], d["psu_outputs"], d["psu_battery"]),
                         (12.0, 5.0, 4.0, True))


class QueryTest(unittest.TestCase):
    def test_categories(self):
        self.assertEqual(understand_query("роутер с сим картой")[1].get("lte_modem"), True)
        self.assertEqual(understand_query("камера AHD 2 мп")[0], "cctv.analog_camera")
        self.assertEqual(understand_query("ip камера 4 мп")[0], "cctv.ip_camera")
        self.assertEqual(understand_query("инжектор poe 30 вт")[1], {"poe_device": "injector", "poe_out_power": 30.0})
        self.assertEqual(understand_query("блок питания 12в 5а")[0], "power.psu")
        self.assertTrue(in_domain("вайфай роутер"))
        self.assertFalse(in_domain("чехол для телефона"))


class CompatTest(unittest.TestCase):
    def item(self, cat, **attrs):
        return Item("p" + str(id(attrs)), cat, "t", attrs)

    def test_analog_formats_superset(self):
        orig = self.item("cctv.analog_camera", analog_format=("ahd", "tvi"), resolution_mp=2.0, focal_length=0.0036)
        only_ahd = self.item("cctv.analog_camera", analog_format=("ahd",), resolution_mp=2.0, focal_length=0.0036)
        four = self.item("cctv.analog_camera", analog_format=("ahd", "tvi", "cvi", "cvbs"), resolution_mp=5.0,
                         focal_length=0.0036, ip_rating="ip67")
        self.assertEqual(check_compat(orig, only_ahd).status, INCOMPATIBLE)
        self.assertNotEqual(check_compat(orig, four).status, INCOMPATIBLE)

    def test_splitter_voltage_only_for_splitters(self):
        s12 = self.item("net.poe", poe_device="splitter", supply_voltage=12.0)
        s5 = self.item("net.poe", poe_device="splitter", supply_voltage=5.0)
        self.assertEqual(check_compat(s12, s5).status, INCOMPATIBLE)
        inj = self.item("net.poe", poe_device="injector", supply_voltage=48.0)
        inj2 = self.item("net.poe", poe_device="injector", supply_voltage=52.0)
        self.assertNotEqual(check_compat(inj, inj2).status, INCOMPATIBLE, "у инжектора напряжение не сверяется")

    def test_lte_router_needs_lte(self):
        lte = self.item("net.wifi", wifi_role="router", wifi_standard="wifi4", lte_modem=True)
        plain = self.item("net.wifi", wifi_role="router", wifi_standard="wifi6")
        self.assertEqual(check_compat(lte, plain).status, INCOMPATIBLE, "нет упоминания 4G — значит модема нет")
        lte6 = self.item("net.wifi", wifi_role="router", wifi_standard="wifi6", lte_modem=True)
        self.assertIn(check_compat(plain, lte6).status, (COMPATIBLE, NEEDS_CHECK), "модем сверху — не помеха")
        self.assertEqual(check_compat(plain, lte).status, INCOMPATIBLE, "Wi-Fi 4 не заменяет Wi-Fi 6")

    def test_router_is_not_access_point(self):
        r = self.item("net.wifi", wifi_role="router", wifi_standard="wifi5")
        ap = self.item("net.wifi", wifi_role="ap", wifi_standard="wifi6")
        self.assertEqual(check_compat(r, ap).status, INCOMPATIBLE)


if __name__ == "__main__":
    unittest.main()
