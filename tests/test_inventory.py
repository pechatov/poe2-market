import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from poe2_market import inventory as inv


def gear(kind, *mods, ilvl=82, rarity="Rare"):
    lines = ["Item Class: " + kind, "Rarity: " + rarity, "Testing", "Example", "--------",
             f"Item Level: {ilvl}", "--------"]
    for tier, line in mods:
        lines.extend([f'{{ Prefix Modifier "Test" (Tier: {tier}) }}', line])
    return "\r\n".join(lines)


class EvaluatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(inv, "CUSTOM", Path(self.temp)))
        self.profile = inv.rules()

    def score(self, text):
        return inv.evaluate(text, self.profile)

    def test_crossbow(self):
        result = self.score(gear("Crossbows", (4, "Adds 49(42-53) to 73(64-81) Cold Damage"),
                                 (5, "Adds 45 to 61 Fire Damage"), (4, "Adds 8 to 134 Lightning Damage"),
                                 (3, "Leeches 6.48(6-6.9)% of Physical Damage as Mana"),
                                 (6, "Gain 15(10-18) Life per enemy killed"),
                                 (6, "Gain 6(6-9) Mana per enemy killed"), ilvl=61))
        self.assertEqual((result["color"], result["score"]), ("red", 9))
        self.assertEqual(result["mods"][-1]["points"], -8)

    def test_sceptre_combo(self):
        result = self.score(gear("Sceptres", (2, "+4 to Level of all Minion Skills"),
                                 (2, "41(40-45)% increased Spirit")))
        self.assertEqual((result["color"], result["score"]), ("purple", 89))
        self.assertTrue(result["bonuses"])

    def test_boots_crafting_and_corruption(self):
        text = gear("Boots", (1, "35% increased Movement Speed"), rarity="Magic")
        result = self.score(text)
        self.assertTrue(result["craft_candidate"])
        self.assertEqual(result["color"], "blue")
        self.assertIsNone(result["divine_range"])
        for status in ("Corrupted", "Mirrored", "Sanctified"):
            self.assertEqual(self.score(text + "\n--------\n" + status)["color"], "red")
        self.assertEqual(self.score(text.replace("82", "79"))["color"], "red")
        self.assertEqual(self.score(text.replace("Tier: 1", "Tier: 3"))["color"], "red")

    def test_magic_pair_with_modest_score_and_old_profile(self):
        config = json.loads((inv.ROOT / "inventory.json").read_text())
        del config["colors"]["blue"], config["craft_min_points"], config["craft_max_tier"], config["craft_max_weak"]
        (Path(self.temp) / "inventory.json").write_text(json.dumps(config))
        self.profile = inv.rules()
        self.assertIn("blue", self.profile[0]["colors"])
        prefix = gear("Boots", (1, "+164 to Armour"), rarity="Magic", ilvl=80)
        pair = prefix + '\n{ Suffix Modifier "of Magma" (Tier: 2) }\n+40% to Fire Resistance'
        result = self.score(pair)
        self.assertEqual((result["score"], result["color"]), (30, "blue"))
        self.assertEqual(result["estimate"]["review_reason"], "craft")
        self.assertEqual((result["craft"]["free_prefix"], result["craft"]["free_suffix"]), (2, 2))
        for bad in (prefix, pair.replace("Tier: 2", "Tier: 5"), pair.replace("Suffix", "Prefix"),
                    pair.replace("+40% to Fire Resistance", "35% reduced Attribute Requirements"),
                    pair + '\n{ Prefix Modifier "Lost" (Tier: 1) }'):
            self.assertEqual(self.score(bad)["color"], "red")
        self.assertEqual(self.score(pair.replace("+40% to Fire Resistance", "Novel stat"))["color"], "gray")
        self.assertEqual(self.score(pair.replace("Tier: 2", "No tier"))["color"], "gray")

    def test_crafting_counts_hybrid_once_and_checks_weapon_class(self):
        bow = gear("Bows", (1, "175% increased Physical Damage\n+100 to Accuracy Rating"), rarity="Magic")
        bow += '\n{ Suffix Modifier "Other" (Tier: 1) }\n25% increased Attack Speed'
        self.assertEqual(self.score(bow)["color"], "blue")
        self.assertEqual(self.score(bow.replace("Attack Speed", "Cast Speed"))["color"], "red")
        self.assertEqual(self.score(bow)["craft"]["free_prefix"], 2)

    def test_craft_space_for_jewels_and_non_equipment(self):
        jewel = gear("Jewels", (1, "+100 to maximum Life"), (1, "+120 to maximum Mana"))
        suffix = '\n{ Suffix Modifier "Test" (Tier: 2) }\n+37% to Fire Resistance'
        self.assertEqual(self.score(jewel + suffix)["craft"]["free_suffix"], 1)
        self.assertFalse(self.score(jewel + suffix * 2)["craft_candidate"])
        for kind in ("Waystones", "Precursor Tablets", "Life Flasks", "Charms", "Relics"):
            self.assertFalse(self.score(gear(kind, (1, "+100 to maximum Life")))["craft_candidate"])

    def test_unknown_is_not_junk(self):
        for item in [gear("Rings"), gear("Rings", (1, "Novel stat")),
                     gear("Body Armours", (1, "to maximum Life"), rarity="Unique"),
                     gear("Rings", (1, "to maximum Life")) + "\nUnidentified",
                     gear("Rings", (1, "+3 to maximum Life"), (3, "Novel stat"))]:
            self.assertEqual(self.score(item)["color"], "gray")
        with self.assertRaises(ValueError):
            self.score("not item text")

    def test_hybrid_and_implicit(self):
        result = self.score(gear("Bows", (1, "175% increased Physical Damage\n+100 to Accuracy Rating"),
                                 (2, "Adds 10 to 18 Physical Damage"))
                            + "\n--------\n{ Implicit Modifier }\n41% increased Attack Speed")
        self.assertEqual(len(result["mods"]), 2)
        self.assertEqual(result["score"], 39 + 27 + 20)

    def test_journal_and_replay(self):
        db = inv.history(Path(self.temp) / "history.sqlite3")
        self.addCleanup(db.close)
        text = gear("Boots", (1, "35% increased Movement Speed"), (2, "+37% to Fire Resistance"), ilvl=60) + "\n--------\nNote: private"
        old = self.score(text)
        ident = inv.record(db, text, old, (1, 1, 2, 2))
        inv.label(db, ident, "red", 3)
        row = db.execute("SELECT item_text,details FROM evaluations").fetchone()
        self.assertNotIn("private", str(row))
        self.assertEqual(json.loads(row[1]), old)
        self.assertEqual(db.execute("SELECT label,sold_ex FROM feedback").fetchone(), ("red", 3))
        (Path(self.temp) / "inventory.json").write_text(json.dumps(dict(self.profile[0], yellow=55)))
        new = inv.evaluate(row[0], inv.rules())
        self.assertNotEqual(new["version"], old["version"])
        self.assertEqual((old["color"], new["color"]), ("yellow", "red"))

    def test_yellow_boundary(self):
        base = (1, "35% increased Movement Speed")
        self.assertEqual(self.profile[0]["yellow"], 50)
        for tier, line, score, expected in [(1, "+100 to Accuracy Rating", 49, "red"),
                                             (3, "+16% to Chaos Resistance", 50, "yellow")]:
            result = self.score(gear("Boots", base, (tier, line), ilvl=65))
            self.assertEqual((result["score"], result["color"]), (score, expected))

    @staticmethod
    def with_stats(item, stats):
        return item.replace("Item Level:", stats + "\n--------\nItem Level:")

    def test_miracle_hunger(self):
        item = gear("Daggers", (1, "98% increased Elemental Damage with Attacks"),
                    (3, "Adds 20 to 33 Physical Damage"), (4, "+1 to Level of all Melee Skills"),
                    (5, "15% increased Attack Speed"), (8, "+8 to Intelligence"))
        result = self.score(self.with_stats(item, "Physical Damage: 40-75 (augmented)\nCold Damage: 6-14 (cold)\n"
                                                  "Attacks per Second: 2.07 (augmented)"))
        self.assertAlmostEqual(result["dps"]["total"], 139.725, delta=.006)
        self.assertEqual(result["dps"]["elemental"], 20.7)
        self.assertEqual((result["score"], result["color"]), (26, "red"))
        self.assertEqual(dict(result["adjustments"])["weak_elemental_scaling"], -10)

    def test_dps_components_and_missing_properties(self):
        item = gear("Bows", (1, "Adds 12 to 30 Fire Damage"))
        self.assertIsNone(inv.weapon_dps(item))
        stats = ("Physical Damage: 20-50\nElemental Damage: 1-11 (fire), 3-17 (lightning), 4-6 (cold)\n"
                 "Cold Damage: 4-6\nChaos Damage: 2-8\nAttacks per Second: 2.00")
        self.assertEqual(inv.weapon_dps(self.with_stats(item, stats)),
                         dict(physical=70, elemental=42, chaos=10, aps=2, total=122))
        self.assertIsNone(inv.weapon_dps(self.with_stats(item, stats.replace("20-50", "90-30"))))

    def test_all_weapon_targets_and_utility(self):
        config = self.profile[0]
        self.assertEqual(set(config["attack_targets"]), inv.ATTACK)
        for kind, (phys, total) in config["attack_targets"].items():
            with self.subTest(kind=kind):
                item = gear(kind, (1, "140% increased Physical Damage"), (1, "Adds 32 to 60 Physical Damage"),
                            (2, "20% increased Attack Speed"), (2, "30% increased Critical Hit Chance"),
                            (3, "31% increased Elemental Damage with Attacks"), ilvl=70)
                for ratio, color in ((.4, "red"), (.75, "yellow"), (1, "purple")):
                    damage = round(phys * ratio)
                    stats = f"Physical Damage: {damage}-{damage}\nAttacks per Second: 1.0"
                    self.assertEqual(self.score(self.with_stats(item, stats))["color"], color)
                stats = f"Lightning Damage: 1-{2*total-1}\nAttacks per Second: 1.0"
                self.assertEqual(self.score(self.with_stats(item, stats))["color"], "purple")
        utility = gear("One Hand Maces", (1, "+4 to Level of all Melee Skills"), (1, "26% increased Attack Speed"))
        result = self.score(self.with_stats(utility, "Physical Damage: 20-40\nAttacks per Second: 1.1"))
        self.assertEqual(result["color"], "blue")
        self.assertEqual(self.score(utility.replace("82", "70"))["color"], "red")
        self.assertEqual(result["estimate"]["reason"], "weapon_affixes")
        self.assertNotIn("low_weapon_dps", dict(result["adjustments"]))

    def test_casters_and_bases(self):
        for kind in ("Staves", "Wands", "Foci"):
            item = gear(kind, (2, "+4 to Level of all Cold Spell Skills"), (1, "50% more Spell Damage"))
            result = self.score(item)
            self.assertEqual(result["color"], "yellow" if kind == "Foci" else "blue")
            self.assertEqual(self.score(item.replace("82", "70"))["color"], "yellow" if kind == "Foci" else "red")
            self.assertNotIn("dps", result)
        single = gear("Rings", (1, "Adds 10 to 20 Physical Damage to Attacks")).replace("Example", "Gold Ring")
        self.assertFalse(self.score(single)["bonuses"])
        self.assertFalse(self.score(single)["adjustments"])
        pair = gear("Rings", (1, "+30 to Intelligence"), (2, "+39% to Fire Resistance"))
        self.assertEqual(self.score(pair.replace("Example", "Gold Ring"))["score"], self.score(pair)["score"]+4)
