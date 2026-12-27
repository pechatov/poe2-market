import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from poe2_market import inventory as inv
from poe2_market import inventory_ml as ml


BOW = """Item Class: Bows
Rarity: Rare
Example
Gemini Bow
--------
Physical Damage: 50-100 (augmented)
Elemental Damage: 5-15, 3-7
Attacks per Second: 1.50
--------
Item Level: 81
--------
36% increased Physical Damage (rune)
--------
{ Implicit Modifier — Attribute }
+14(10-15) to Strength
--------
{ Fractured Prefix Modifier "Test" (Tier: 1) }
76(75-79)% increased Physical Damage
+182(165-190) to Accuracy Rating
{ Suffix Modifier "Other" (Tier: 2) }
+12(10-12)% to Cold Resistance
--------
Mirrored
Note: ~price 100 divine"""


class AdapterTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(inv, "CUSTOM", self.folder))
        self.enterContext(patch.object(inv.market, "economy", return_value=None))
        self.enterContext(patch.object(inv.market, "comparable", return_value={}))
        self.catalog = {
            "mapping": {"Bow:P1:fractured:# to accuracy rating|#% increased physical damage": ["Hybrid", None],
                        "Bow:S2:explicit:#% to cold resistance": [None, "stat_12"]},
            "implicit": {"Bow": ["# to strength"]},
            "bases": {"Bow": ["Gemini Bow"]},
        }

    def adapt(self, text):
        return ml.adapt(text, inv.parse(text), self.catalog)

    def test_hybrid_and_implicit(self):
        row, unknown, skipped, issues = self.adapt(BOW.replace("\n", "\r\n"))
        self.assertEqual((unknown, skipped, issues), ([], [], []))
        self.assertEqual((row["category"], row["ilvl"], row["corrupted"]), ("Bow", 81, False))
        self.assertEqual((row["free_prefix"], row["free_suffix"]), (2, 2))
        self.assertEqual((row["dps"], row["pdps"], row["edps"]), (135, 112.5, 22.5))
        self.assertEqual(row["implicit_json"], [{"description": "+14 to strength"}])
        a, b, c = row["explicit_json"]
        self.assertEqual(a["modId"], b["modId"])
        self.assertEqual((a["family"], b["family"], a["rawTier"]), ("Hybrid", "Hybrid", "P1"))
        self.assertEqual(c["hash"], "explicit.stat_12")
        self.assertNotIn("divine", json.dumps(row))

    def test_skip_only_unknown_implicit(self):
        model = Mock()
        model.routes = {"Bow": (None, [])}
        model.classify.return_value = {"ge1": False}
        evaluator = ml.Evaluator(model, self.catalog)
        features = Mock()
        features.numeric.return_value = {}
        self.enterContext(patch.dict(sys.modules, {"poe2fun_d.features": features}))
        text = BOW.replace("{ Implicit Modifier", "{ Implicit Modifier }\n20% more Ignite duration\n{ Implicit Modifier")
        result = evaluator.evaluate(text, inv.parse(text))
        expected = self.adapt(BOW)[0]
        model.classify.assert_called_once_with(expected)
        self.assertEqual(features.numeric.call_args.args[0].implicit_json, expected["implicit_json"])
        self.assertEqual(result["skipped_implicit"], ["20% more ignite duration"])
        self.assertTrue(result["parser_complete"])
        self.assertEqual(result["color"], "red")

        self.catalog["implicit"].clear()
        self.catalog["mapping"].pop("Bow:S2:explicit:#% to cold resistance")
        result = evaluator.evaluate(BOW, inv.parse(BOW))
        self.assertEqual(result["normalized"]["implicit_json"], [])
        self.assertEqual(result["skipped_implicit"], ["+14 to strength"])
        self.assertIn("+12% to cold resistance", result["unknown_modifiers"])
        self.assertFalse(result["parser_complete"])
        self.assertEqual(result["color"], "gray")

    def test_missing_data(self):
        _, unknown, _, issues = self.adapt(BOW.replace(" (Tier: 1)", "").replace("1.50", "x"))
        self.assertEqual(len(unknown), 2)
        self.assertEqual(issues, ["missing_dps", "missing_tier"])
        self.assertTrue(self.adapt(BOW.replace("Mirrored", "Corrupted"))[0]["corrupted"])

    def test_no_guess_between_families(self):
        self.assertIsNone(ml.identity_for({("X", None), ("Y", None)}))
        self.assertEqual(ml.identity_for({("X", None), (None, "stat_1")}), ("X", None))

    def test_routing(self):
        router = ml.Router()
        profile = inv.rules()
        old = router.evaluate(BOW, profile)
        self.assertNotIn("ml", old)
        router.model = Mock()
        router.model.evaluate.return_value = {"color": "green", "score": .3}
        router.mode = "shadow"
        shadow = router.evaluate(BOW, profile)
        self.assertEqual(shadow["color"], old["color"])
        self.assertEqual(shadow["ml"]["score"], .3)
        router.mode = "catboost"
        live = router.evaluate(BOW, profile)
        self.assertEqual((live["color"], live["divine_range"]), ("green", [1, None]))
        self.assertEqual(live["ml"]["legacy_color"], old["color"])
        for x in (BOW.replace("Rare", "Magic"), BOW.replace("Bows", "Targes")):
            self.assertEqual(router.evaluate(x, profile)["ml"]["reason"], "legacy")
        hidden = BOW.replace("Mirrored", "Unidentified")
        self.assertEqual(router.evaluate(hidden, profile)["color"], "gray")
        self.assertEqual(router.model.evaluate.call_count, 2)
        router.model = None
        self.assertEqual(router.evaluate(BOW, profile)["color"], old["color"])

    def test_modes(self):
        router = ml.Router()
        with patch.object(ml, "MODE", self.folder / "mode"), patch.object(ml.Evaluator, "load") as load:
            for mode in ("typo", "shadow", "catboost", "legacy"):
                ml.MODE.write_text(mode)
                router.reload()
                self.assertEqual(router.mode, mode if mode != "typo" else "legacy")
            load.assert_called_once()
