"""Части поиска, не требующие нейросети (запуск из .venv: нужен snowballstemmer)."""

import unittest

try:
    from searchfast.search import BM25, _attr_match, expand_query, query_category, tokenize, understand_query
    HAVE = True
except ImportError:
    HAVE = False


@unittest.skipUnless(HAVE, "нет snowballstemmer — запустите из .venv")
class TokenizeTest(unittest.TestCase):
    def test_stemming_matches_word_forms(self):
        self.assertEqual(tokenize("коммутатора")[0], tokenize("коммутатор")[0])

    def test_codes_normalized(self):
        self.assertIn("tlsg1008p", tokenize("Коммутатор TL-SG1008P"))
        self.assertIn("tlsg1008p", tokenize("tlsg1008p"))


@unittest.skipUnless(HAVE, "нет snowballstemmer — запустите из .venv")
class BM25Test(unittest.TestCase):
    def test_rare_term_wins(self):
        docs = {1: tokenize("жесткий диск 2 ТБ"), 2: tokenize("жесткий диск видеонаблюдение 2 ТБ"),
                3: tokenize("коммутатор 8 портов")}
        res = BM25(docs).search(tokenize("диск видеонаблюдение"), 3)
        self.assertEqual(res[0][0], 2)
        self.assertNotIn(3, [d for d, _ in res])


@unittest.skipUnless(HAVE, "нет snowballstemmer — запустите из .venv")
class QueryUnderstandingTest(unittest.TestCase):
    def test_concepts(self):
        _, added = expand_query("чем запитать камеры по сетевому кабелю")
        self.assertIn("PoE", added)

    def test_head_noun_decides_category(self):
        self.assertEqual(query_category("диск для записи с камер"), "storage.hdd")
        self.assertEqual(query_category("камера с записью на диск"), "cctv.ip_camera")

    def test_constraints(self):
        cat, want = understand_query(expand_query("диск для записи с камер 2 терабайта")[0])
        self.assertEqual(cat, "storage.hdd")
        self.assertEqual(want, {"capacity": 2000.0, "surveillance_class": True})

    def test_domain_vocabulary(self):
        from searchfast.search import in_domain
        for q in ("сигейт скайхок", "камутатор пое", "хиквижн регистратор", "провод для локальной сети", "сфп модуль"):
            self.assertTrue(in_domain(q), q)
        for q in ("холодильник двухкамерный", "Айфон 17 про макс 512 гб е sim", "кабель для зарядки iphone"):
            self.assertFalse(in_domain(q), q)

    def test_attr_match(self):
        self.assertEqual(_attr_match("capacity", 2000.0, 2000.0), 1.0)
        self.assertEqual(_attr_match("capacity", 2000.0, 4000.0), 0.5)
        self.assertEqual(_attr_match("capacity", 2000.0, 1000.0), -1.0)
        self.assertEqual(_attr_match("surveillance_class", True, None), 0.0)
        self.assertEqual(_attr_match("surveillance_class", True, False), -1.0)


if __name__ == "__main__":
    unittest.main()
