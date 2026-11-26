import math
import tempfile
import unittest
from pathlib import Path

from searchfast.evaluation import (bootstrap_ci, load_qrels, mrr, ndcg, paired_bootstrap_p, precision, recall,
                                   save_judgment, score_run)


class MetricsTest(unittest.TestCase):
    QR = {"a": 3, "b": 2, "c": 0, "d": 1}

    def test_ndcg_hand_computed(self):
        # выдача b, a: DCG = (2^2-1)/log2(2) + (2^3-1)/log2(3) = 3 + 7/1.585
        # идеал a, b, d: IDCG@2 = 7 + 3/1.585
        expected = (3 + 7 / math.log2(3)) / (7 + 3 / math.log2(3))
        self.assertAlmostEqual(ndcg(["b", "a"], self.QR, 2), expected)
        self.assertAlmostEqual(ndcg(["a", "b", "d"], self.QR, 3), 1.0)

    def test_unjudged_counts_as_zero(self):
        self.assertEqual(ndcg(["x", "y"], self.QR, 2), 0.0)

    def test_mrr_precision_recall(self):
        ranked = ["c", "d", "b", "a"]
        self.assertAlmostEqual(mrr(ranked, self.QR, 10), 1 / 3)        # первая оценка ≥ 2 на 3-м месте
        self.assertAlmostEqual(precision(ranked, self.QR, 4), 0.5)
        self.assertAlmostEqual(recall(ranked, self.QR, 3), 0.5)

    def test_score_run_skips_unjudged_queries(self):
        s = score_run("x", {"q1": ["a"], "q2": ["a"]}, {"q1": self.QR})
        self.assertEqual(list(s.per_query), ["q1"])

    def test_statistics(self):
        lo, hi = bootstrap_ci([0.5] * 20)
        self.assertEqual((lo, hi), (0.5, 0.5))
        self.assertLess(paired_bootstrap_p([0.1] * 30, [0.9] * 30), 0.01)
        self.assertGreater(paired_bootstrap_p([0.9] * 30, [0.1] * 30), 0.99)


class StorageTest(unittest.TestCase):
    def test_save_and_load(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "qrels.json"
            save_judgment("q1", "mpn:tp-link:TLSG1008P", 3, "тест", p)
            save_judgment("q1", "mpn:tp-link:TLSG1008P", 2, "тест", p)     # переоценка заменяет
            self.assertEqual(load_qrels(p), {"q1": {"mpn:tp-link:TLSG1008P": 2}})
            with self.assertRaises(ValueError):
                save_judgment("q1", "k", 5, "тест", p)


class KappaTest(unittest.TestCase):
    def test_kappa(self):
        from searchfast.evaluation import cohen_kappa
        self.assertAlmostEqual(cohen_kappa([0, 1, 2, 3], [0, 1, 2, 3]), 1.0)
        # po = (25 + 10) / 50 = 0.7; pe = (35·30 + 15·20) / 2500 = 0.54; κ = 0.16 / 0.46
        a = [1] * 25 + [1] * 10 + [0] * 5 + [0] * 10
        b = [1] * 25 + [0] * 10 + [1] * 5 + [0] * 10
        self.assertAlmostEqual(cohen_kappa(a, b, labels=(0, 1), weights=None), 0.16 / 0.46)


if __name__ == "__main__":
    unittest.main()
