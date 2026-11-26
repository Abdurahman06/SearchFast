import unittest

from searchfast.mcda import Criterion, dominates, entropy_weights, pareto, sensitivity, topsis


class TopsisTest(unittest.TestCase):
    def test_hand_computed_example(self):
        # A=(3,4), B=(4,3); c1 benefit, c2 cost, веса 0.5/0.5.
        # Нормы столбцов = 5 → v_A=(0.3,0.4), v_B=(0.4,0.3); идеал = B, антиидеал = A.
        res = topsis([[3, 4], [4, 3]], [Criterion("c1", "benefit", 0.5), Criterion("c2", "cost", 0.5)])
        self.assertAlmostEqual(res.closeness[0], 0.0)
        self.assertAlmostEqual(res.closeness[1], 1.0)
        self.assertEqual(res.rank, [2, 1])
        self.assertAlmostEqual(res.d_plus[0], (0.1 ** 2 * 2) ** 0.5)

    def test_closeness_in_unit_interval_and_dominant_wins(self):
        m = [[10, 100, 3], [12, 90, 4], [8, 120, 2], [12, 80, 5]]
        crit = [Criterion("ports", "benefit", 0.3), Criterion("price", "cost", 0.5), Criterion("tier", "benefit", 0.2)]
        res = topsis(m, crit)
        self.assertTrue(all(0 <= c <= 1 for c in res.closeness))
        self.assertEqual(res.rank[3], 1)        # не хуже всех по всем критериям
        self.assertEqual(res.rank[2], 4)

    def test_scale_invariance(self):
        crit = [Criterion("a", "benefit", 0.6), Criterion("b", "cost", 0.4)]
        r1 = topsis([[1, 5], [2, 7], [3, 9]], crit)
        r2 = topsis([[1000, 5], [2000, 7], [3000, 9]], crit)
        for x, y in zip(r1.closeness, r2.closeness):
            self.assertAlmostEqual(x, y)

    def test_weights_are_renormalized(self):
        res = topsis([[1, 2], [2, 1]], [Criterion("a", "benefit", 2), Criterion("b", "benefit", 2)])
        self.assertEqual(res.weights, {"a": 0.5, "b": 0.5})

    def test_identical_alternatives(self):
        res = topsis([[1, 1], [1, 1]], [Criterion("a", "benefit", 1), Criterion("b", "cost", 1)])
        self.assertEqual(res.closeness, [0.5, 0.5])

    def test_missing_worst(self):
        crit = [Criterion("a", "benefit", 0.5), Criterion("b", "cost", 0.5)]
        res = topsis([[None, 5], [2, 7], [3, 9]], crit, missing="worst")
        self.assertEqual(res.imputed, [(0, "a")])
        self.assertIsNotNone(res.closeness[0])

    def test_missing_with_known_worst(self):
        # все известные значения «да»: без подсказки пропуск стал бы «да», с подсказкой — «нет»
        crit = [Criterion("surv", "benefit", 0.5), Criterion("price", "cost", 0.5)]
        res = topsis([[None, 5], [1, 5]], crit, worst={"surv": 0.0})
        self.assertGreater(res.closeness[1], res.closeness[0])

    def test_missing_exclude_item(self):
        crit = [Criterion("a", "benefit", 0.5), Criterion("b", "cost", 0.5)]
        res = topsis([[None, 5], [2, 7], [3, 9]], crit, missing="exclude_item")
        self.assertIsNone(res.closeness[0])
        self.assertIsNone(res.rank[0])
        self.assertEqual(sorted(r for r in res.rank if r), [1, 2])

    def test_missing_exclude_criterion(self):
        crit = [Criterion("a", "benefit", 0.5), Criterion("b", "cost", 0.5)]
        res = topsis([[None, 5], [2, 7], [3, 9]], crit, missing="exclude_criterion")
        self.assertEqual(res.dropped_criteria, ["a"])
        self.assertEqual(res.rank[0], 1)        # только цена: самый дешёвый


class ParetoTest(unittest.TestCase):
    def test_dominance(self):
        self.assertTrue(dominates([2, 1], [1, 2], ["benefit", "cost"]))
        self.assertFalse(dominates([2, 3], [1, 2], ["benefit", "cost"]))
        self.assertFalse(dominates([1, 1], [1, 1], ["benefit", "cost"]))

    def test_front(self):
        m = [[10, 100], [12, 90], [8, 120], [12, 110]]
        dom = pareto(m, ["benefit", "cost"])
        self.assertEqual(dom[1], [])            # Парето-оптимален
        self.assertIn(1, dom[0])
        self.assertIn(1, dom[3])


class WeightsTest(unittest.TestCase):
    def test_entropy_prefers_discriminating_criterion(self):
        w = entropy_weights([[1, 10], [1, 50], [1, 90]], ["same", "varied"])
        self.assertAlmostEqual(sum(w.values()), 1.0)
        self.assertGreater(w["varied"], 0.99)

    def test_sensitivity_stable_for_dominant(self):
        crit = [Criterion("a", "benefit", 0.5), Criterion("b", "cost", 0.5)]
        share, points = sensitivity([[3, 1], [1, 3], [2, 2]], crit)
        self.assertEqual(share, 1.0)
        self.assertEqual(len(points), 8)


if __name__ == "__main__":
    unittest.main()
