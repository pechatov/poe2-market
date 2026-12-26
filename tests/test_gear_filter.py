import importlib.util
import unittest

HAS_ML = all(importlib.util.find_spec(k) for k in ("numpy", "catboost"))

if HAS_ML:
    import numpy as np

    from tools.gear_filter.audit import totals
    from tools.gear_filter.features import transform
    from tools.gear_filter.train import evaluate


@unittest.skipUnless(HAS_ML, "requires the optional ml dependencies")
class FilterTests(unittest.TestCase):
    def test_clean_schema(self):
        fields = {
            "#% to fire resistance": 30,
            "#% to lightning resistance": 20,
            "#% to all elemental resistances": 12,
            "#% to chaos resistance": 15,
            "# to intelligence": 15,
            "# to strength": 25,
            "# to all attributes": 10,
            "# to maximum life": 100,
            "# to maximum mana": 80,
            "#% increased strength": 8,
            "#% to maximum cold resistance": 4,
            "#% increased maximum life": 7,
            "pseudo.count_resistances": 4,
            "pseudo.total_strength": 35,
            "pseudo.total_all_attributes": 10,
            "pseudo.total_all_elemental_resistances": 12,
        }
        data = np.array([list(fields.values()), [0] * len(fields)], dtype="f4")
        names, x = transform(list(fields), data)
        self.assertEqual(
            dict(zip(names, x[0])),
            {
                "pseudo.total_elemental_resistance": 86,
                "pseudo.maximum_elemental_resistance": 4,
                "pseudo.total_chaos_resistance": 15,
                "pseudo.total_resistance": 101,
                "pseudo.total_attributes": 70,
                "pseudo.total_life": 170,
                "pseudo.total_mana": 130,
                "#% increased maximum life": 7,
            },
        )

    def test_maximum_elemental_resistance(self):
        names = [
            "#% to maximum cold resistance",
            "#% to maximum lightning resistance",
            "#% to maximum fire resistance",
            "#% to all maximum elemental resistances",
            "#% to all maximum resistances",
            "#% to maximum chaos resistance",
            "#% to lightning resistance",
        ]
        # The first row is shield I124. Its +35 lightning is a regular resistance.
        x = np.array([[3, 1, 0, 0, 0, 0, 35], [0, 0, 2, 1, 2, 5, 0]], dtype="f4")
        schema, data = transform(names, x)
        self.assertEqual(
            schema,
            [
                "pseudo.total_elemental_resistance",
                "pseudo.maximum_elemental_resistance",
            ],
        )
        np.testing.assert_array_equal(data, [[35, 4], [0, 11]])
        _, missing = transform(names[-1:], x[:, -1:], schema)
        np.testing.assert_array_equal(missing, [[35, 0], [0, 0]])
        _, legacy = transform(names, x, names[3:5])
        np.testing.assert_array_equal(legacy, [[0, 0], [1, 2]])

    def test_schema_is_fitted_on_train(self):
        names = ["#% to cold resistance", "#% increased movement speed"]
        schema, _ = transform(names, np.array([[1, 20], [2, 30]], dtype="f4"))
        self.assertEqual(
            schema,
            ["pseudo.total_elemental_resistance", "pseudo.increased_movement_speed"],
        )
        selected, z = transform(names, np.zeros((1, 2)), schema)
        self.assertEqual(selected, schema)
        np.testing.assert_array_equal(z, [[0, 0]])

    def test_thresholds(self):
        # The interval [0.5, 3] belongs to neither evaluation class.
        price = np.array([0.1, 0.2, 0.4, 0.5, 3.0, 3.1, 4.0])
        score = np.array([-2.0, -1.0, 3.0, 0.0, -3.0, -2.0, 0.0])
        cheap, high = price < 0.5, price > 3
        self.assertEqual(
            evaluate(score, -1, cheap, high),
            {"reviewed": 4, "false_positives": 2, "missed": 1},
        )
        result = totals(
            "demo",
            {
                "score": score,
                "cheap": cheap,
                "costly": high,
                "cut": -1,
                "overlap": np.zeros_like(cheap),
            },
            np.ones_like(cheap),
        )
        self.assertEqual(
            (result["low_score"], result["strong"], result["fp"], result["default_fp"]),
            (1, 1, 2, 1),
        )
