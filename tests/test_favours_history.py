"""Run with the installed Favours integration on PYTHONPATH."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from favours import Offer, identify, mean_label, render
from favours_history import History, summarize


def reward(x=0, name="Ring", price=10, count=1):
    return Offer(x, 0, 1, 1, name, count=count, price=price, source="exchange")


class HistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.history = History(Path(tmp.name) / "history.sqlite3")
        self.addCleanup(self.history.close)

    def record(self, offers, roll=None, league="Test"):
        return self.history.record(roll, league, offers, {"divine": 300, "chaos": 3})

    def test_stack_totals_and_unknowns(self):
        offers = [
            reward(price=1.25, count=4),
            reward(1, price=10),
            reward(2, price=None),
            reward(3, count=0),
            Offer(4, 0, 1, 1, source="unknown"),
        ]
        _, stats = self.record(offers)
        self.assertEqual(stats, summarize(offers))
        self.assertEqual(
            (stats.priced, stats.items, stats.average, stats.per_roll), (2, 5, 7.5, 15)
        )
        rows = self.history.db.execute(
            "SELECT unit_ex,quantity,total_ex,divine_ex,chaos_ex FROM observations ORDER BY x"
        ).fetchall()
        self.assertEqual(tuple(rows[0]), (1.25, 4, 5, 300, 3))
        self.assertEqual(tuple(rows[3]), (10, None, None, 300, 3))
        self.assertEqual(self.history.path.stat().st_mode & 0o777, 0o600)

    def test_cached_refresh_and_reopen(self):
        o = reward()
        o.cached, o.quote_source, o.source = True, "trade", "pending"
        rid, stats = self.record([o])
        self.assertEqual(stats.average, 10)
        self.assertEqual(
            self.history.db.execute("SELECT source FROM observations").fetchone()[0],
            "trade",
        )
        o.price, o.cached, o.source = 12, False, "trade"
        self.record([o], rid)
        self.history.close()
        o.price, o.cached, o.source = 8, True, "pending"
        rid2, stats = self.record([o])
        self.assertEqual(
            (rid2, stats.rolls, stats.items, stats.average), (rid, 1, 1, 12)
        )
        o.price, o.cached, o.source = None, False, "empty"
        _, stats = self.record([o], rid2)
        self.assertIsNone(stats.average)
        self.assertIsNone(stats.per_roll)

    def test_purchase_reroll_and_leagues(self):
        offers = [reward(), reward(1, price=30)]
        rid, _ = self.record(offers)
        second, stats = self.record(offers[1:])
        self.assertEqual((rid, 2, 40), (second, stats.items, stats.total))
        fresh, stats = self.record([reward(name="Gloves", price=5)])
        self.assertNotEqual(fresh, rid)
        self.assertEqual(
            (stats.items, stats.rolls, stats.average, stats.per_roll), (3, 2, 15, 22.5)
        )
        _, stats = self.record([reward(price=77)], league="Other")
        self.assertEqual((stats.items, stats.rolls, stats.average), (1, 1, 77))
        _, stats = self.record(offers)
        self.assertEqual((stats.items, stats.rolls), (5, 3))

    def test_ctrl_c_merges_slots(self):
        offers = [
            Offer(x, y, 1, 1, source="unknown") for y in range(3) for x in range(2)
        ] + [reward(2)]
        rid, _ = self.record(offers)
        sword = identify(
            offers,
            [("", "Sword", "Redbeak", 2, 3, "Sword")],
            "1 2\nUnique\nRedbeak\nSword\n1",
        )
        sword.price = 8
        _, stats = self.record(offers, rid)
        self.assertEqual((stats.items, stats.priced, stats.total), (2, 2, 18))
        _, stats = self.record([Offer(0, 0, 1, 1, source="unknown"), reward(2)])
        self.assertEqual((stats.items, stats.priced, stats.total), (2, 2, 18))

    def test_no_prices_and_empty_capture(self):
        self.assertEqual(self.record([]), (None, None))
        _, stats = self.record([reward(price=None)])
        self.assertIsNone(stats.per_roll)
        _, stats = self.record([reward(name="New", price=25)])
        self.assertEqual((stats.rolls, stats.priced_rolls, stats.per_roll), (2, 1, 25))

    def test_lock_or_storage_error(self):
        self.history.path.mkdir()
        with self.assertLogs("favours_history", level="ERROR"):
            self.assertEqual(self.record([reward()]), (None, None))
        self.history.path.rmdir()
        self.assertEqual(self.record([reward()])[1].average, 10)

    def test_full_panel(self):
        offers = [
            Offer(i % 12, i // 12, 1, 1, "Ring", price=201, source="trade")
            for i in range(20)
        ]
        _, stats = self.record(offers)
        self.assertEqual(mean_label(stats.average, 300), "0.67 div")
        with patch("favours.ImageDraw.ImageDraw.text", autospec=True) as draw:
            panel = render(offers, "Test", divine=300, history=stats)
        calls = draw.call_args_list
        self.assertIn("20/20", [c.args[2] for c in calls])
        self.assertTrue(all(c.args[1][1] < panel.height - 6 for c in calls))
