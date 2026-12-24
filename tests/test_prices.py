import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from poe2_market import favours_market as market
from poe2_market import favours_prices as prices

from poe2_market.poe2_prices import GROUPS

os.environ.setdefault("POE_LEAGUE", "L")
from collect import normalize
from service import SCHEMA, publish


def document():
    rows = [
        ["Currency", "exalted", "Exalted Orb", "", "", 0, None, 1],
        ["UniqueWeapons", "1", "Shortsword", "Redbeak", "", 0, 42, 5],
        ["Ritual", "omen", "Omen", "", "", 0, None, 0.75],
        ["PrecursorTablets", "2", "Tablet", "Tablet", "Rare", 0, 25, 7],
    ]
    counts = dict.fromkeys(GROUPS, 0)
    for row in rows:
        counts[row[0]] += 1
    return {
        "version": 1,
        "stamp": int(time.time()) - 30,
        "league": "L",
        "rates": {"exalted": 1, "divine": 315, "chaos": 14},
        "counts": counts,
        "rows": rows,
    }


class PriceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.db"
        self.frame = self.path.with_suffix(".scan")
        self.frame.touch()
        for obj, k, value in [
            (prices, "PATH", self.path),
            (market, "CACHE", self.path.parent),
        ]:
            override = patch.object(obj, k, value)
            override.start()
            self.addCleanup(override.stop)
        self.doc = document()
        prices.write_snapshot(self.doc, self.path)

    def test_stash_prices(self):
        for category in ("Runes", "SoulCores", "Idols", "Abyss"):
            self.doc["rows"].append([category, category, category, "", "", 0, None, 63])
            self.doc["counts"][category] += 1
        self.doc["rows"].append(["Runes", "unknown", "Rune", "", "", 0, None, None])
        self.doc["counts"]["Runes"] += 1
        prices.write_snapshot(self.doc, self.path)
        prices.export_stash(self.path)
        data = json.loads(self.path.with_name("stash-runes.json").read_text())
        self.assertEqual(data["league"], "L")
        self.assertEqual(data["stamp"], self.doc["stamp"])
        self.assertEqual(set(data["prices"]), {"Runes", "SoulCores", "Idols", "Abyss"})
        self.assertEqual(list(map(float, data["prices"]["Runes"])), [4.5, 63, 0.2])

    def test_runeshape_prices(self):
        self.doc["rows"].extend(
            [
                ["Expedition", "thaumaturgic-flux-19", "Thaumaturgic Flux (Level 19)", "", "", 0, None, 1.75],
                ["UncutGems", "uncut-skill-gem-20", "Uncut Skill Gem (Level 20)", "", "", 0, None, 1030.5],
                ["Verisium", "verisium", "Verisium", "", "", 0, None, 0.000025],
                ["Forgemarks", "crimson-iron", "Crimson Iron", "", "", 0, None, 1.2],
                ["Runes", "missing-rune", "Missing Rune", "", "", 0, None, None],
                ["Breach", "dup-a", "Duplicate Item", "", "", 0, None, 10],
                ["Fragments", "dup-b", "Duplicate Item", "", "", 0, None, 12],
            ]
        )
        for cat in ("Expedition", "UncutGems", "Verisium", "Forgemarks", "Runes", "Breach", "Fragments"):
            self.doc["counts"][cat] += 1
        prices.write_snapshot(self.doc, self.path)
        prices.export_runeshape(self.path)
        dest = self.path.with_name("runeshape-prices.json")
        data = json.loads(dest.read_text())
        self.assertEqual(data["league"], "L")
        self.assertEqual(data["stamp"], self.doc["stamp"])
        self.assertEqual(data["prices"]["exalted orb"], "1.000000000")
        self.assertEqual(data["prices"]["omen"], "0.750000000")
        self.assertEqual(data["prices"]["thaumaturgic flux (level 19)"], "1.750000000")
        self.assertEqual(data["prices"]["uncut skill gem (level 20)"], "1030.500000000")
        self.assertEqual(data["prices"]["verisium"], "0.000025000")
        self.assertEqual(data["prices"]["crimson iron"], "1.200000000")
        self.assertNotIn("e-", data["prices"]["verisium"].lower())
        self.assertNotIn("missing rune", data["prices"])
        self.assertNotIn("duplicate item", data["prices"])
        self.assertNotIn("shortsword", data["prices"])
        self.assertNotIn("redbeak", data["prices"])

    def test_sync_and_export_writes_both_files(self):
        with patch.object(prices, "sync", return_value=False):
            prices.sync_and_export()
        self.assertTrue(self.path.with_name("stash-runes.json").is_file())
        self.assertTrue(self.path.with_name("runeshape-prices.json").is_file())

    def test_wrong_league_variant_and_base(self):
        self.assertIsNone(prices.PriceBook("Other").lookup("Omen", ""))
        book = prices.PriceBook("L")
        self.assertIsNone(book.lookup("Tablet", "Tablet"))
        self.assertIsNone(book.lookup("Other", "Redbeak"))
        self.assertEqual(book.lookup("Shortsword", "Redbeak"), 5)

    def test_atomic_refresh(self):
        m = market.Market("L", Mock())
        self.doc["rows"][1][-1] = 50
        self.doc["stamp"] += 1
        prices.write_snapshot(self.doc, self.path)
        self.assertTrue(m.rates_due())
        m.refresh_rates()
        self.assertEqual(m.quote("Shortsword", "Redbeak", "Unique"), (50, "local", 0))
        before = self.path.read_bytes()
        self.doc["rows"].pop()
        with self.assertRaises(ValueError):
            prices.write_snapshot(self.doc, self.path)
        self.assertEqual(before, self.path.read_bytes())

    def test_network_failure_keeps_snapshot(self):
        before = self.path.read_bytes()
        with patch("urllib.request.build_opener") as opener:
            opener.return_value.open.side_effect = TimeoutError()
            with self.assertRaises(TimeoutError):
                prices.sync(self.path)
        self.assertEqual(before, self.path.read_bytes())
        self.path.write_bytes(b"invalid")
        with self.assertLogs("poe2_market.favours_prices", level="WARNING"):
            self.assertFalse(prices.PriceBook("L").stamp)

    def test_archive_and_rollback(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript(SCHEMA)
        publish(db, self.doc)
        self.doc["stamp"] += 1
        self.doc["rows"][1][-1] = 54
        publish(db, self.doc)
        self.doc["stamp"] += 1
        self.doc["rows"].append(self.doc["rows"][1])
        self.doc["counts"]["UniqueWeapons"] += 1
        with self.assertRaises(sqlite3.IntegrityError):
            publish(db, self.doc)
        self.assertEqual(
            db.execute("SELECT count(*) FROM price_history").fetchone()[0], 8
        )
        self.assertEqual(
            db.execute(
                "SELECT unit_ex FROM current_prices WHERE name='Redbeak'"
            ).fetchone()[0],
            54,
        )

    def test_unified_rates(self):
        feeds = {
            g: {
                "core": {"primary": "divine", "rates": {"exalted": 125, "chaos": 12}},
                "items": [],
                "lines": [],
            }
            for g in GROUPS
        }
        feeds["Currency"]["core"] = {
            "primary": "divine",
            "rates": {"exalted": 312, "chaos": 24},
            "items": [{"name": "Divine Orb", "id": "divine"}],
        }
        feeds["UniqueArmours"]["lines"] = [
            {"id": 1, "name": "X", "primaryValue": 0.5, "baseType": "Coat"}
        ]
        snapshot = normalize(feeds)
        self.assertEqual(snapshot["rows"][-1][-1], 156)
        self.assertEqual(snapshot["rates"]["chaos"], 13)
