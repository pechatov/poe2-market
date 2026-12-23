import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import favours as ui
import favours_market as market
import favours_prices as prices

from poe2_prices import GROUPS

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

    def test_local_only(self):
        self.doc["stamp"] -= 7201
        prices.write_snapshot(self.doc, self.path)
        trade, pool = Mock(), Mock()
        with (
            patch.object(market, "get", side_effect=AssertionError),
            patch.object(ui, "publish"),
        ):
            m = market.Market("L", trade)
            items = [
                ui.Offer(0, 0, 1, 1, "Omen", group="Omen"),
                ui.Offer(1, 0, 1, 1, "Shortsword", "Redbeak", "Unique"),
            ]
            job = ui.PriceUpdates(self.frame, items, m, pool)
            job.step()
            self.assertEqual([o.price for o in items], [0.75, 5])
            self.assertTrue(all(o.source == "local_old" for o in items))
            pool.submit.assert_not_called()
            trade.prices.assert_not_called()

    def test_fallback_one_item(self):
        trade = Mock()
        trade.prices.return_value = [("divine", 1), ("chaos", 2), ("exalted", 30)]
        m = market.Market("L", trade)
        items = [
            ui.Offer(0, 0, 1, 1, "Omen", group="Omen"),
            ui.Offer(1, 0, 1, 1, "Ring", "Missing", "Unique"),
        ]
        with (
            patch.object(market, "get", side_effect=AssertionError),
            ui.ThreadPoolExecutor(max_workers=2) as pool,
        ):
            job = ui.PriceUpdates(self.frame, items, m, pool)
            job.step()
            self.assertEqual(list(job.jobs), [items[1].item])
            next(iter(job.jobs.values())).result(timeout=2)
            job.step()
        self.assertEqual([o.price for o in items], [0.75, 30])
        self.assertEqual([o.source for o in items], ["local", "trade"])
        trade.prices.assert_called_once()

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
        with self.assertLogs("favours_prices", level="WARNING"):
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
