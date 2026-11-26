import unittest

from searchfast.validate import validate_llm_payload, validate_value

TEXT = "Коммутатор 8 портов PoE+, общий бюджет PoE 120 Вт, неуправляемый"


class ValidateTest(unittest.TestCase):
    def v(self, code, value, unit=None, evidence=None, text=TEXT, cat="net.switch"):
        return validate_value(code, value, unit, evidence, text, cat)

    def test_ok_converts_to_base_unit(self):
        r = self.v("poe_budget", 120, "Вт", "общий бюджет PoE 120 Вт")
        self.assertEqual(r.status, "ok")
        self.assertEqual(r.extraction.value, 120.0)
        self.assertGreaterEqual(r.extraction.start, 0)

    def test_hallucinated_evidence(self):
        self.assertEqual(self.v("poe_budget", 240, "Вт", "бюджет PoE 240 Вт").status, "no_evidence")

    def test_value_not_in_evidence(self):
        self.assertEqual(self.v("poe_budget", 150, "Вт", "общий бюджет PoE 120 Вт").status, "value_mismatch")

    def test_bad_unit(self):
        self.assertEqual(self.v("poe_budget", 120, "кг", "общий бюджет PoE 120 Вт").status, "bad_unit")

    def test_out_of_range(self):
        text = "Коммутатор, бюджет PoE 12000 Вт"
        self.assertEqual(self.v("poe_budget", 12000, "Вт", "бюджет PoE 12000 Вт", text).status, "out_of_range")

    def test_enum_synonym_and_bad_enum(self):
        r = self.v("poe_standard", ["PoE+"], None, "8 портов PoE+")
        self.assertEqual((r.status, r.extraction.value), ("ok", ("802.3at",)))
        self.assertEqual(self.v("managed", "супер-управляемый", None, "неуправляемый").status, "bad_enum")

    def test_unknown_attribute_for_category(self):
        self.assertEqual(self.v("wavelength_tx", 1310, "нм", "1310").status, "unknown_attribute")

    def test_fuzzy_evidence_with_different_punctuation(self):
        r = self.v("poe_budget", 120, "W", "Общий бюджет PoE - 120 Вт")
        self.assertEqual(r.status, "ok")
        self.assertLess(r.extraction.confidence, 0.8)

    def test_payload(self):
        res = validate_llm_payload({"attributes": [
            {"code": "ports_rj45", "value": 8, "evidence": "8 портов"},
            {"code": "managed", "value": "unmanaged", "evidence": "неуправляемый"},
            {"code": "poe_budget", "value": 500, "unit": "Вт", "evidence": "бюджет 500 Вт"},
        ]}, TEXT, "net.switch")
        self.assertEqual([r.status for r in res], ["ok", "ok", "no_evidence"])


if __name__ == "__main__":
    unittest.main()
