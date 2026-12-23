import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import favours as ui
import favours_market as market
from favours_history import History

REVERSE = """
import json,sys
pair=[json.loads(sys.stdin.readline()) for _ in range(2)]
for req in reversed(pair):
    body=json.dumps({"result":[req["path"]]})
    print(json.dumps({"id":req["id"],"status":200,"headers":[],"body":body}),flush=True)
sys.stdin.readline()
"""


class ParallelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cache = patch.object(market, "CACHE", self.root)
        cache.start()
        self.addCleanup(cache.stop)
        self.trade = market.Trade()
        self.addCleanup(self.trade.close)
        self.frame = self.root / "a.scan"
        self.frame.touch()
        self.history = History(self.root / "h.sqlite3")
        self.addCleanup(self.history.close)

    def test_reversed_replies_single_bridge(self):
        popen = subprocess.Popen

        def spawn(args, **kw):
            return popen([sys.executable, "-u", "-c", REVERSE], **kw)

        self.trade.capacity["search"] = 2
        with (
            patch.object(subprocess, "Popen", side_effect=spawn) as start,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            paths = ["search/one", "search/two"]
            jobs = [pool.submit(self.trade.request, path) for path in paths]
            results = [job.result(timeout=4)["result"][0] for job in jobs]
            self.assertEqual(results, ["/api/trade2/" + p for p in paths])
            start.assert_called_once()
            self.assertFalse(self.trade.pending)

    def test_shared_budget_and_cancel(self):
        headers = [
            ("x-rate-limit-policy", "shared"),
            ("x-rate-limit-rules", "ip,account"),
            ("x-rate-limit-ip", "10:5:10"),
            ("x-rate-limit-ip-state", "1:5:0"),
            ("x-rate-limit-account", "4:30:60"),
            ("x-rate-limit-account-state", "3:30:0"),
        ]
        for category in ("search", "fetch"):
            self.trade.limits(category, 200, headers)
        with patch.object(self.trade, "_dispatch") as send:
            with self.assertRaises(market.TradeWait):
                self.trade.request("fetch/test")
            self.frame.unlink()
            with self.assertRaises(market.TradeWait):
                self.trade.request("search/test", frame=self.frame)
            send.assert_not_called()

    def test_retry_and_auth_block_both(self):
        with patch.object(self.trade, "_dispatch") as send:
            self.trade.limits("search", 429, [("retry-after", "35")])
            for c in ("search", "fetch"):
                with self.assertRaises(market.TradeWait):
                    self.trade.request(c + "/test")
            self.trade.limits("fetch", 403, [])
            for c in ("search", "fetch"):
                with self.assertRaises(market.TradeError):
                    self.trade.request(c + "/test")
            send.assert_not_called()

    def test_parallel_quotes_dedup_and_timer(self):
        gate = threading.Barrier(2)

        def quote(base, *args):
            gate.wait(timeout=2)
            return (1 if base == "A" else 5, "trade", 10)

        book = Mock(league="A")
        book.rates_due.return_value = False
        book.quote.side_effect = quote
        offers = [ui.Offer(x, 0, 1, 1, b) for x, b in enumerate("AAB")]
        timer = ui.ScanTimer(self.history, "A")
        with ThreadPoolExecutor(max_workers=ui.WORKERS) as pool:
            job = ui.PriceUpdates(self.frame, offers, book, pool, self.history, timer)
            job.step()
            self.assertEqual(len(job.jobs), 2)
            for task in job.jobs.values():
                task.result(timeout=3)
            job.step()
            job.step()
            job.cancel()
        self.assertEqual([o.price for o in offers], [1, 1, 5])
        self.assertEqual(book.quote.call_count, 2)
        self.assertEqual(timer.outcome, "complete")
        self.assertEqual(self.history.scan_times("A"), (timer.elapsed, 1))
        self.assertEqual(
            self.history.db.execute("SELECT count(*) FROM scans").fetchone()[0], 1
        )

    def test_scan_averages_by_league(self):
        with patch.object(
            time, "monotonic", side_effect=[10, 13, 14, 19, 20, 21, 22, 28, 30, 55]
        ):
            for league, outcome in [
                ("A", "complete"),
                ("A", "complete"),
                ("A", "cancelled"),
                ("A", "failed"),
                ("B", "complete"),
            ]:
                timer = ui.ScanTimer(self.history, league)
                timer.finish(outcome)
                timer.finish("cancelled")
        self.history.close()
        self.assertEqual(self.history.scan_times("A"), (4, 2))
        self.assertEqual(self.history.scan_times("B"), (25, 1))
        self.assertEqual(
            self.history.db.execute("SELECT count(*) FROM scans").fetchone()[0], 5
        )

    def test_pending_then_cancel(self):
        book = Mock(league="L")
        book.rates_due.return_value = False
        book.quote.side_effect = market.TradeWait(time.time() + 60)
        timer = ui.ScanTimer(self.history, "L")
        offers = [ui.Offer(0, 0, 1, 1, "X")]
        with ThreadPoolExecutor(max_workers=2) as pool:
            job = ui.PriceUpdates(self.frame, offers, book, pool, self.history, timer)
            job.step()
            self.assertRaises(market.TradeWait, next(iter(job.jobs.values())).result)
            job.step()
            self.assertIsNone(timer.elapsed)
            self.frame.unlink()
            job.cancel()
        self.assertEqual(timer.outcome, "cancelled")
        self.assertEqual(self.history.scan_times("L"), (None, 0))
