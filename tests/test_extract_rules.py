import unittest

from searchfast.extract_rules import as_dict, extract
from searchfast.text import clean_text


class SfpExtractionTest(unittest.TestCase):
    def test_lx_module(self):
        d = as_dict(extract("Модуль SFP 1000BASE-LX, 1310нм, SM, 20км, Duplex LC, DDM, совместим с Cisco", "net.sfp"))
        self.assertEqual(d, {"sfp_form": "sfp", "data_rate": 1000.0, "wavelength_tx": 1310.0, "fiber_mode": "sm",
                             "reach": 20000.0, "connector": "lc", "ddm": True, "vendor_coding": "cisco"})

    def test_bidi_module(self):
        d = as_dict(extract("Трансивер SFP+ 10G BiDi WDM Tx1270/Rx1330nm 20km LC DDM -40~+85°C", "net.sfp"))
        self.assertEqual(d["sfp_form"], "sfp+")
        self.assertEqual(d["data_rate"], 10000.0)
        self.assertEqual((d["wavelength_tx"], d["wavelength_rx"]), (1270.0, 1330.0))
        self.assertTrue(d["bidi"])
        self.assertEqual(d["temp_range"], "industrial")

    def test_sfp_10g_in_model_name_becomes_sfp_plus(self):
        d = as_dict(extract("SFP-10G-LR модуль, 1310 нм, 10 км, одномод, LC, без DDM", "net.sfp"))
        self.assertEqual(d["sfp_form"], "sfp+")
        self.assertEqual(d["fiber_mode"], "sm")
        self.assertFalse(d["ddm"])

    def test_line_rate_is_mapped_to_nominal(self):
        d = as_dict(extract("Модуль SFP 1.25G 1550nm 80km SC, промышленный", "net.sfp"))
        self.assertEqual(d["data_rate"], 1000.0)
        self.assertEqual(d["temp_range"], "industrial")
        self.assertEqual(d["connector"], "sc")

    def test_copper_module(self):
        d = as_dict(extract("Модуль SFP 1000BASE-T RJ45 100м", "net.sfp"))
        self.assertEqual((d["fiber_mode"], d["connector"], d["reach"]), ("copper", "rj45", 100.0))

    def test_ambiguous_wavelength_is_not_extracted(self):
        d = as_dict(extract("Модуль SFP 1310нм или 1550нм на выбор", "net.sfp"))
        self.assertNotIn("wavelength_tx", d)

    def test_long_reach_implies_single_mode(self):
        ex = {e.code: e for e in extract("Трансивер SFP 1.25G 1310nm 20km LC DDM", "net.sfp")}
        self.assertEqual(ex["fiber_mode"].value, "sm")
        self.assertEqual(ex["fiber_mode"].evidence, "20km")
        self.assertLess(ex["fiber_mode"].confidence, 0.9)
        short = {e.code: e.value for e in extract("SFP+ 10G 850nm 300m LC", "net.sfp")}
        self.assertNotIn("fiber_mode", short)

    def test_implied_value_has_lower_confidence(self):
        ex = {e.code: e for e in extract("SFP 1000BASE-SX LC", "net.sfp")}
        self.assertEqual(ex["fiber_mode"].value, "mm")
        self.assertLess(ex["fiber_mode"].confidence, 0.9)


class SwitchExtractionTest(unittest.TestCase):
    def test_desktop_poe_switch(self):
        d = as_dict(extract("Коммутатор неуправляемый TP-Link TL-SG1008P, 8x1000Base-T, 4 порта PoE+, "
                            "бюджет PoE 64 Вт, настольный", "net.switch"))
        self.assertEqual(d, {"managed": "unmanaged", "ports_rj45": 8.0, "port_speed_max": 1000.0, "poe_ports": 4.0,
                             "poe_standard": ("802.3at",), "poe_budget": 64.0, "form_factor_net": "desktop"})

    def test_rack_switch(self):
        d = as_dict(extract('Управляемый L2 коммутатор 24xGE + 4xSFP+, PoE 802.3af/at 370W, 19"', "net.switch"))
        self.assertEqual(d["managed"], "l2")
        self.assertEqual((d["ports_rj45"], d["ports_sfp"]), (24.0, 4.0))
        self.assertEqual(d["poe_standard"], ("802.3af", "802.3at"))
        self.assertEqual(d["poe_budget"], 370.0)
        self.assertEqual(d["form_factor_net"], "rack19")

    def test_uplinks_are_counted(self):
        d = as_dict(extract("PoE коммутатор 8 портов 10/100 Мбит/с + 2 uplink 1 Гбит/с, PoE 120W", "net.switch"))
        self.assertEqual(d["ports_rj45"], 10.0)
        self.assertEqual(d["port_speed_max"], 100.0)
        self.assertEqual(d["uplink_speed"], 1000.0)
        self.assertEqual(d["poe_budget"], 120.0)

    def test_web_managed_is_smart_not_l2(self):
        d = as_dict(extract("Web-управляемый коммутатор 16 портов", "net.switch"))
        self.assertEqual(d["managed"], "smart")
        self.assertEqual(d["ports_rj45"], 16.0)

    def test_per_port_power_is_not_budget(self):
        d = as_dict(extract("Коммутатор 8xFE, PoE 802.3af, 15.4 Вт на порт", "net.switch"))
        self.assertNotIn("poe_budget", d)


class RealCatalogPatternsTest(unittest.TestCase):
    """Записи из реальных каталогов КомТек и КСК."""

    def test_semistructured_switch(self):
        d = as_dict(extract("Коммутатор Cudy FS1016 Количество портов (общее): 16/Порты: Fast Ethernet "
                            "(10/100 Мбит/с)/Стоечный/Неуправляемый/", "net.switch"))
        self.assertEqual((d["ports_rj45"], d["port_speed_max"]), (16.0, 100.0))
        self.assertEqual((d["managed"], d["form_factor_net"]), ("unmanaged", "rack19"))

    def test_title_only_switches(self):
        self.assertEqual(as_dict(extract("Коммутатор Tenda SG105 Гигабитный с 5 портами", "net.switch"))
                         ["ports_rj45"], 5.0)
        d = as_dict(extract("Коммутатор 8PORT 10/100/1000M ST3108GS NETIS", "net.switch"))
        self.assertEqual((d["ports_rj45"], d["port_speed_max"]), (8.0, 1000.0))

    def test_hdd_series_from_model_code(self):
        d = as_dict(extract("Жесткий диск Seagate [ST4000VX015] 4TB", "storage.hdd"))
        self.assertEqual((d["surveillance_class"], d["disk_form"]), (True, "3.5"))
        d = as_dict(extract("Жесткий диск Seagate Barracuda [ST500LM030] 500GB", "storage.hdd"))
        self.assertEqual((d["surveillance_class"], d["disk_form"]), (False, "2.5"))
        d = as_dict(extract("Жесткий диск WD Blue [WD20EARZ] 2TB", "storage.hdd"))
        self.assertFalse(d["surveillance_class"])

    def test_cyrillic_poe_and_duplicate_port_groups(self):
        d = as_dict(extract("Коммутатор TP-Link TL-SG1008P 8-port Gigabit Switch с 4 портами РоЕ", "net.switch"))
        self.assertEqual(d["poe_ports"], 4.0)
        d = as_dict(extract("Коммутатор DGS-1005A, 5x1000Mbps. 5 портов 10/100/1000 Мбит/с", "net.switch"))
        self.assertEqual(d["ports_rj45"], 5.0)

    def test_no_poe_mention_means_zero_poe_ports(self):
        ex = {e.code: e for e in extract("Коммутатор Cudy GS1024", "net.switch")}
        self.assertEqual(ex["poe_ports"].value, 0.0)
        self.assertLess(ex["poe_ports"].confidence, 0.8)
        d = as_dict(extract("PoE коммутатор 8 портов", "net.switch"))
        self.assertNotIn("poe_ports", d)               # PoE есть, число портов не указано

    def test_sfp_ports_and_budget_variants(self):
        d = as_dict(extract("Коммутатор Smart L2 Switch 8х1000Base-T PoE, 2х1000Base-X SFP, PoE Budget 130W", "net.switch"))
        self.assertEqual((d["ports_rj45"], d["ports_sfp"], d["poe_budget"]), (8.0, 2.0, 130.0))
        self.assertEqual(as_dict(extract("Коммутатор IP-COM G3310F, 8 port, SFPx2", "net.switch"))["ports_sfp"], 2.0)
        self.assertEqual(as_dict(extract("Коммутатор D-Link DGS-1250-28X/A1A 24G 4SFP+ управляемый", "net.switch"))
                         ["ports_sfp"], 4.0)

    def test_negation_in_same_sentence(self):
        text = ("Жесткий диск Seagate 2Tb Barracuda (ST2000DM005). Модель предназначена для настольного компьютера "
                "и не позиционируется как специализированный накопитель для NAS, серверов или видеонаблюдения.")
        ex = {e.code: e for e in extract(text, "storage.hdd")}
        self.assertFalse(ex["surveillance_class"].value)
        self.assertTrue(ex["surveillance_class"].evidence.startswith("не позиционируется"))
        d = as_dict(extract("Диск WD Purple. Не шумит. Для видеонаблюдения 24/7", "storage.hdd"))
        self.assertTrue(d["surveillance_class"])          # «Не шумит» — другое предложение
        d = as_dict(extract("Диск работает без перерывов в системах видеонаблюдения", "storage.hdd"))
        self.assertTrue(d["surveillance_class"])

    def test_dahua_nvr_model_code(self):
        ex = {e.code: e for e in extract("Видеорегистратор Dahua DHI-NVR4216-16P-4KS3", "cctv.nvr")}
        self.assertEqual((ex["channels"].value, ex["hdd_bays"].value, ex["poe_ports"].value), (16.0, 2.0, 16.0))
        self.assertLess(ex["channels"].confidence, 0.8)     # знание о производителе, не текст
        self.assertEqual(ex["channels"].evidence, "DHI-NVR4216-16P")


class OtherCategoriesTest(unittest.TestCase):
    def test_camera(self):
        d = as_dict(extract("IP-камера 2Мп цилиндрическая, объектив 2.8 мм, ИК до 30 м, H.265+/H.264, IP67, "
                            "PoE 802.3af, ONVIF, 12В DC", "cctv.ip_camera"))
        self.assertEqual(d["resolution_mp"], 2.0)
        self.assertAlmostEqual(d["focal_length"], 0.0028)
        self.assertEqual(d["ir_range"], 30.0)
        self.assertEqual(set(d["video_codec"]), {"h265p", "h264"})
        self.assertEqual(d["supply_voltage"], 12.0)
        self.assertTrue(d["onvif"])

    def test_nvr(self):
        d = as_dict(extract("Видеорегистратор IP 8-канальный, входящий поток до 80 Мбит/с, 1 SATA до 10 ТБ, "
                            "H.265, 8 портов PoE", "cctv.nvr"))
        self.assertEqual((d["channels"], d["incoming_bitrate"], d["hdd_bays"]), (8.0, 80.0, 1.0))
        self.assertEqual(d["hdd_max_capacity"], 10000.0)
        self.assertEqual(d["poe_ports"], 8.0)

    def test_hdd(self):
        d = as_dict(extract('Жёсткий диск Seagate SkyHawk 2TB 3.5" SATA III 5400rpm для видеонаблюдения', "storage.hdd"))
        self.assertEqual(d, {"surveillance_class": True, "capacity": 2000.0, "disk_form": "3.5",
                             "disk_interface": "sata3", "rpm": 5400.0})

    def test_cable(self):
        d = as_dict(extract("Кабель витая пара UTP Cat5e 4x2x0.5, медь, 305м", "cable.twisted_pair"))
        self.assertEqual(d, {"shielding": "utp", "cable_cat": "cat5e", "conductor": "cu", "pack_length": 305.0})


class EvidenceTest(unittest.TestCase):
    def test_evidence_points_into_clean_text(self):
        raw = "<b>Модуль</b> SFP&nbsp;1310нм 20км LC"
        clean = clean_text(raw)
        for e in extract(raw, "net.sfp"):
            self.assertEqual(clean[e.start:e.end], e.evidence)


if __name__ == "__main__":
    unittest.main()
