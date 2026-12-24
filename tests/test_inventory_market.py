import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from poe2_market import inventory as inv
from poe2_market import inventory_market as market
from test_inventory import gear

os.environ.setdefault("POE_LEAGUE", "L")
import gear as collector


class MarketTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(inv, "CUSTOM", self.folder))
        self.enterContext(patch.object(market, "MARKET", self.folder / "test.sqlite3"))
        self.enterContext(patch.object(market, "PATH", self.folder / "economy.sqlite3"))
        self.profile = inv.rules()
        self.league = self.profile[0]["league"]
        self.stamp = int(time.time())

    def publish(self, rows, stamp=None):
        market.write({"league": self.league, "groups": {
            "test": {"batch": 12, "stamp": stamp or self.stamp, "rows": rows}}},
            '"v1"', market.MARKET)

    def score(self, text):
        return inv.evaluate(text, self.profile)

    def test_thresholds(self):
        for amount, expected in ((.99, "red"), (1, "yellow"), (2.99, "yellow"), (3, "green"),
                                 (9.99, "green"), (10, "purple"), (150, "purple")):
            self.assertEqual(market.COLORS[market.band(amount)], expected)

    def test_only_same_base_and_corruption(self):
        mods = [(1, "+155 to maximum Life"), (1, "+42% to Fire Resistance"),
                (1, "+42% to Cold Resistance"), (1, "+42% to Lightning Resistance")]
        rows = [[base, "rare", corrupted, ask, [0]*5, mods]
                for base, corrupted, ask in (("Gold Ring", False, 12), ("Gold Ring", True, 1),
                                              ("Iron Ring", False, 2)) for _ in range(6)]
        self.publish(rows)
        text = gear("Rings", *mods)
        for name, expected in (("Gold Ring", "purple"), ("Iron Ring", "yellow")):
            result = self.score(text.replace("Example", name))
            self.assertEqual(result["color"], expected)
            self.assertEqual(result["estimate"]["matches"], 6)
        self.assertEqual(self.score(text.replace("Example", "Gold Ring") + "\n--------\nCorrupted")["color"], "yellow")
        self.assertEqual(self.score(text)["estimate"]["matches"], 0)
        with patch.object(market.time, "time", return_value=self.stamp + market.AGE + 1):
            self.assertEqual(self.score(text.replace("Example", "Gold Ring"))["estimate"]["source"], "rules")
        with self.assertRaises(ValueError):
            self.publish([], self.stamp - 2*market.AGE)
        self.assertEqual(self.score(text.replace("Example", "Gold Ring"))["color"], "purple")

    def test_sceptre_values_override_low_mods(self):
        text = gear("Sceptres", (1, "+4(3-4) to Level of all Minion Skills"),
                    (1, "60(55-65)% increased Spirit"), (5, "12% reduced Attribute Requirements"),
                    (5, "10% increased Light Radius"), (6, "Gain 11 Life per enemy killed"),
                    (7, "Grants 3 Mana per enemy killed"))
        for base in ("Rattling Sceptre", "Shrine Sceptre", "Chronal Sceptre"):
            r = self.score(text.replace("Example", base))
            self.assertEqual((r["color"], r["estimate"]["spirit_pct"]), ("purple", 60))
        modest = text.replace("60(55-65)", "25(20-29)")
        self.assertEqual(self.score(modest.replace("Example", "Rattling Sceptre"))["color"], "purple")
        self.assertEqual(self.score(modest.replace("Example", "Omen Sceptre"))["color"], "green")
        self.assertNotEqual(self.score(text.replace("+4(3-4)", "+2"))["color"], "purple")

    def test_weapon_requires_five_relevant_mods(self):
        for kind, mods in [
            ("Bows", ("180% increased Physical Damage", "Adds 30 to 62 Physical Damage",
                      "26% increased Attack Speed", "40% increased Critical Hit Chance", "Fires 2 additional Arrows")),
            ("Wands", ("+4 to Level of all Cold Spell Skills", "80% more Spell Damage",
                       "30% increased Cast Speed", "60% increased Critical Hit Chance for Spells",
                       "Gain 30% of Damage as Extra Cold Damage"))]:
            rolls = [(1, line) for line in mods]
            bad = [(1, "+65 to Intelligence"), (1, "20% increased Light Radius")]
            weak = self.score(gear(kind, *rolls[:4], *bad))
            self.assertEqual((weak["color"], len(weak["estimate"]["useful"])), ("red", 4))
            good = self.score(gear(kind, *rolls, bad[-1]))
            self.assertEqual((good["color"], len(good["estimate"]["useful"])), ("purple", 5))

    def test_build_and_base_rules(self):
        mods = [(1, "+135 to maximum Life"), (1, "18% increased Rarity of Items found")]
        text = gear("Rings", *mods)
        self.assertIn("build_affixes", dict(self.score(text.replace("Example", "Gold Ring"))["adjustments"]))
        magic = gear("Rings", *mods, rarity="Magic").replace("Testing\r\nExample", "Radiant Gold Ring of Glory")
        self.assertEqual(self.score(magic)["base"], "Gold Ring")
        self.assertGreater(len(inv.base_catalog()), 1800)
        self.assertEqual(inv.base_catalog()["Vile Robe"]["defence"], ["energy_shield"])

    def test_named_items_and_stack(self):
        with sqlite3.connect(market.PATH) as db:
            db.execute("CREATE TABLE metadata(league, stamp, rates)")
            db.execute("INSERT INTO metadata VALUES (?,?,?)", (self.league, self.stamp, json.dumps({"divine": 300})))
            db.execute("CREATE TABLE prices(base,name,variant,category,corrupted,unit_ex)")
            db.execute("INSERT INTO prices VALUES ('Heavy Belt','Headhunter','','UniqueAccessories',0,4500)")
            db.execute("INSERT INTO prices VALUES ('Divine Orb','','','Currency',0,300)")
        belt = "Item Class: Belts\nRarity: Unique\nHeadhunter\nHeavy Belt\n--------\nItem Level: 82"
        self.assertEqual(self.score(belt)["color"], "purple")
        self.assertEqual(self.score(belt + "\nUnidentified")["color"], "gray")
        text = "Item Class: Stackable Currency\nRarity: Currency\nDivine Orb\n--------\nStack Size: 3/10"
        self.assertEqual(self.score(text)["color"], "green")

    def test_compact_data_only(self):
        row = collector.compact({"base": "Gold Ring", "id": "private", "tradeUrl": "private",
                                 "rarity": "rare", "price": 5, "corrupted": False,
                                 "explicitMods": [{"tier": 2, "text": "+127 to maximum life"}]})
        self.assertNotIn("private", repr(row))
        self.assertEqual(row[-1], [[2, "+127 to maximum life"]])
        self.assertIsNone(collector.compact({"price": -1}))
