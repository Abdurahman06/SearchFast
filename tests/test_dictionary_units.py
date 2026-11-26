import unittest

from searchfast.dictionary import CATEGORIES, attribute, category, validate_dictionary
from searchfast.text import clean_text, mpn_norm, normalize_for_match
from searchfast.units import find_quantities, format_value, parse_quantity


class DictionaryTest(unittest.TestCase):
    def test_dictionary_is_consistent(self):
        self.assertEqual(validate_dictionary(), [])

    def test_every_leaf_category_has_critical_attributes(self):
        for c in CATEGORIES:
            if c.parent is not None:
                self.assertTrue(any(ca.critical for ca in c.attributes), c.code)

    def test_lookup(self):
        self.assertEqual(category("net.sfp").attr("reach").compat, "gte")
        self.assertEqual(attribute("poe_standard").enum("802.3at").ord, 2)


class TextTest(unittest.TestCase):
    def test_mpn_norm_replaces_cyrillic_homoglyphs(self):
        self.assertEqual(mpn_norm("DS-2СD1023G0-IU"), mpn_norm("DS-2CD1023G0-IU"))
        self.assertEqual(mpn_norm("tl-sg 1008/p"), "TLSG1008P")

    def test_clean_text(self):
        self.assertEqual(clean_text("<p>8&times;GE&nbsp;порты</p>  PoE–бюджет"), "8xGE порты PoE-бюджет")

    def test_normalize_for_match(self):
        self.assertEqual(normalize_for_match("Бюджет PoE: 120 Вт!"), "бюджет poe 120 вт")


class UnitsTest(unittest.TestCase):
    def test_parse_by_dimension(self):
        self.assertEqual(parse_quantity("бюджет 120 Вт", "power").base_value, 120)
        self.assertEqual(parse_quantity("дальность 20км", "length").base_value, 20000)
        self.assertEqual(parse_quantity("скорость 1,25G", "bitrate").base_value, 1250)
        self.assertAlmostEqual(parse_quantity("объектив 2.8 мм", "length").base_value, 0.0028)

    def test_same_letters_different_dimensions(self):
        # «m» — метры при разборе длины и Мбит/с при разборе скорости
        self.assertEqual(parse_quantity("300m", "length").base_value, 300)
        self.assertEqual(parse_quantity("100M", "bitrate").base_value, 100)
        # «Gb/s» — гигабиты, а не гигабайты
        self.assertEqual(parse_quantity("SATA 6Gb/s", "bitrate").base_value, 6000)

    def test_no_match_inside_model_codes(self):
        self.assertEqual(find_quantities("DS-2CD1023G0-IU", "bitrate"), [])
        self.assertEqual(find_quantities("1000 Мбит/с", "length"), [])

    def test_format_value(self):
        self.assertEqual(format_value("reach", 20000), "20 км")
        self.assertEqual(format_value("focal_length", 0.0028), "2.8 мм")


if __name__ == "__main__":
    unittest.main()
