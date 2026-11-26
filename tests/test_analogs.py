import unittest
from datetime import datetime, timedelta, timezone

from searchfast.analogs import (COMPATIBLE, INCOMPATIBLE, NEEDS_CHECK, Item, Offer, best_offer, check_compat,
                                find_analogs, original_gaps)

NOW = datetime(2026, 11, 8, 12, 0, tzinfo=timezone.utc)
FRESH = NOW - timedelta(days=1)

# Тестовые данные вымышлены: поставщики, бренды и цены не являются реальными.
LX_20KM = {"sfp_form": "sfp", "data_rate": 1000.0, "fiber_mode": "sm", "wavelength_tx": 1310.0,
           "connector": "lc", "reach": 20000.0, "vendor_coding": "cisco", "ddm": True}


def sfp(id_, price=None, tier="factory", stock="in_stock", checked=FRESH, warranty=12, lead=2, **over):
    attrs = dict(LX_20KM)
    for k, v in over.items():
        if v is None:
            attrs.pop(k, None)
        else:
            attrs[k] = v
    offers = [] if price is None else [Offer("Поставщик A", price, stock_status=stock, checked_at=checked,
                                             warranty_months=warranty, lead_time_days=lead)]
    return Item(id_, "net.sfp", f"Модуль {id_}", attrs, brand=f"Brand-{id_}", brand_tier=tier, offers=offers)


class CompatTest(unittest.TestCase):
    def setUp(self):
        self.orig = sfp("ORIG", tier="a_brand")

    def test_identical_is_compatible(self):
        self.assertEqual(check_compat(self.orig, sfp("A", 1000)).status, COMPATIBLE)

    def test_better_reach_is_compatible_worse_is_not(self):
        self.assertEqual(check_compat(self.orig, sfp("A", 1000, reach=40000.0)).status, COMPATIBLE)
        v = check_compat(self.orig, sfp("B", 1000, reach=10000.0))
        self.assertEqual(v.status, INCOMPATIBLE)
        self.assertIn("хуже оригинала", v.problems[0].message)

    def test_wrong_wavelength(self):
        v = check_compat(self.orig, sfp("C", 1000, wavelength_tx=1550.0))
        self.assertEqual(v.status, INCOMPATIBLE)
        self.assertEqual(v.problems[0].code, "wavelength_tx")

    def test_unknown_critical_needs_check(self):
        v = check_compat(self.orig, sfp("D", 1000, vendor_coding=None))
        self.assertEqual(v.status, NEEDS_CHECK)
        self.assertIn("уточнить", v.problems[0].message)

    def test_unknown_on_original_is_reported_once(self):
        orig = sfp("O2", connector=None)
        self.assertEqual(check_compat(orig, sfp("A", 1000)).status, COMPATIBLE)
        self.assertEqual(original_gaps(orig), ["connector"])
        self.assertEqual(original_gaps(sfp("O3")), [])

    def test_missing_noncritical_is_only_warning(self):
        v = check_compat(self.orig, sfp("E", 1000, ddm=False))
        self.assertEqual(v.status, COMPATIBLE)
        self.assertEqual([w.code for w in v.warnings], ["ddm"])

    def test_bidi_pair_must_match_exactly(self):
        orig = sfp("BIDI", bidi=True, wavelength_tx=1310.0, wavelength_rx=1550.0)
        same = sfp("B1", 1000, bidi=True, wavelength_tx=1310.0, wavelength_rx=1550.0)
        mirrored = sfp("B2", 1000, bidi=True, wavelength_tx=1550.0, wavelength_rx=1310.0)
        duplex = sfp("B3", 1000)                     # обычный двухволоконный модуль
        self.assertEqual(check_compat(orig, same).status, COMPATIBLE)
        self.assertEqual(check_compat(orig, mirrored).status, INCOMPATIBLE)
        self.assertEqual(check_compat(orig, duplex).status, INCOMPATIBLE)
        # для обычного оригинала длина волны приёма не проверяется
        self.assertNotIn("wavelength_rx", [c.code for c in check_compat(self.orig, duplex).checks])

    def test_other_category(self):
        cam = Item("CAM", "cctv.ip_camera", "Камера", {})
        self.assertEqual(check_compat(self.orig, cam).status, INCOMPATIBLE)

    def test_switch_poe_standard_order(self):
        orig = Item("SW", "net.switch", "", {"ports_rj45": 8.0, "port_speed_max": 1000.0, "poe_ports": 8.0,
                                             "poe_standard": ("802.3af",), "poe_budget": 120.0, "managed": "unmanaged",
                                             "ports_sfp": 0.0})
        better = Item("SW2", "net.switch", "", {**orig.attrs, "poe_standard": ("802.3af", "802.3at"),
                                                "poe_budget": 150.0})
        weaker = Item("SW3", "net.switch", "", {**orig.attrs, "poe_budget": 65.0})
        self.assertEqual(check_compat(orig, better).status, COMPATIBLE)
        self.assertEqual(check_compat(orig, weaker).status, INCOMPATIBLE)


class OfferTest(unittest.TestCase):
    def test_best_offer_skips_stale_and_out_of_stock(self):
        item = sfp("A")
        item.offers = [Offer("S1", 500, stock_status="out_of_stock", checked_at=FRESH),
                       Offer("S2", 600, checked_at=NOW - timedelta(days=30)),
                       Offer("S3", 900, checked_at=FRESH),
                       Offer("S4", 100, currency="USD", checked_at=FRESH)]
        self.assertEqual(best_offer(item, NOW).supplier, "S3")


class RankingTest(unittest.TestCase):
    def test_full_cycle(self):
        orig = sfp("ORIG", tier="a_brand")
        cands = [
            sfp("CHEAP_FACTORY", 900, tier="factory"),
            sfp("EXPENSIVE_ABRAND", 4500, tier="a_brand", warranty=36),
            sfp("NONAME", 850, tier="noname", warranty=None),
            sfp("UNKNOWN_CODING", 700, vendor_coding=None),
            sfp("WRONG_WL", 500, wavelength_tx=1550.0),
            sfp("NO_STOCK", 800, stock="out_of_stock"),
            sfp("STALE", 800, checked=NOW - timedelta(days=20)),
        ]
        ranking, incompatible = find_analogs(orig, cands, now=NOW, include_incompatible=True)
        ids = [v.item.id for v in ranking.verdicts]
        self.assertEqual([v.item.id for v in incompatible], ["WRONG_WL"])
        self.assertEqual({v.item.id for v in ranking.excluded_no_offer}, {"NO_STOCK", "STALE"})
        # совместимые идут раньше требующих проверки, даже если те дешевле
        self.assertEqual(ids[-1], "UNKNOWN_CODING")
        self.assertEqual(set(ids[:3]), {"CHEAP_FACTORY", "EXPENSIVE_ABRAND", "NONAME"})
        self.assertEqual([v.rank for v in ranking.verdicts], [1, 2, 3, 4])
        # пропуск гарантии у NONAME заполнен худшим значением и отмечен
        noname = next(v for v in ranking.verdicts if v.item.id == "NONAME")
        self.assertIn("warranty", noname.imputed)
        self.assertTrue(all(0 <= v.closeness <= 1 for v in ranking.verdicts))

    def test_price_weight_changes_leader(self):
        orig = sfp("ORIG", tier="a_brand")
        cands = [sfp("CHEAP", 900, tier="factory", warranty=12), sfp("PREMIUM", 4500, tier="a_brand", warranty=36)]
        price_only = {"price": 1.0}
        quality_only = {"brand_tier": 0.5, "warranty": 0.5}
        r1, _ = find_analogs(orig, cands, group_weights=price_only, now=NOW)
        r2, _ = find_analogs(orig, cands, group_weights=quality_only, now=NOW)
        self.assertEqual(r1.verdicts[0].item.id, "CHEAP")
        self.assertEqual(r2.verdicts[0].item.id, "PREMIUM")


if __name__ == "__main__":
    unittest.main()
