"""Verify saved offers without market requests or writes to the user's history."""

import sqlite3
import tempfile
from pathlib import Path
from time import perf_counter
from unittest.mock import Mock, patch

import favours as ui
import favours_market as market
import favours_prices as prices
from favours_history import History
from PIL import Image


def main():
    source = prices.PATH.with_name("favours-history.sqlite3")
    db = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    league = db.execute("SELECT league FROM rolls ORDER BY id DESC LIMIT 1").fetchone()[
        0
    ]
    pool = Mock()
    trade = Mock()
    missed = []
    checked = 0
    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.object(market, "get", side_effect=AssertionError("HTTP called")),
    ):
        history = History(Path(tmp) / "history.db")
        for row in db.execute(
            "SELECT id FROM rolls WHERE league=? ORDER BY id", (league,)
        ):
            frame = Path(tmp) / f"{row['id']}.scan"
            frame.touch()
            offers = [
                ui.Offer(
                    r["x"],
                    r["y"],
                    r["width"],
                    r["height"],
                    r["base"],
                    r["name"],
                    r["item_class"],
                    r["quantity"] or 0,
                )
                for r in db.execute(
                    'SELECT * FROM observations WHERE roll_id=? AND base!="" ORDER BY y,x',
                    (row["id"],),
                )
            ]
            start = perf_counter()
            m = market.Market(league, trade, frame)
            timer = ui.ScanTimer(history, league)
            job = ui.PriceUpdates(frame, offers, m, pool, history, timer)
            job.step()
            elapsed = perf_counter() - start
            missed.extend(o.name or o.base for o in offers if o.source != "local")
            checked += len(offers)
            print(
                row["id"],
                len(offers),
                f"{elapsed * 1000:.1f}ms",
                round(sum(o.total_ex or 0 for o in offers), 2),
            )
            with Image.open(frame.with_suffix(".bmp")) as im:
                assert im.size == (1410, 703)
        history.close()
    db.close()
    print("Checked", checked, "misses", missed, "jobs", pool.submit.call_count)
    trade.prices.assert_not_called()
    pool.submit.assert_not_called()
    assert not missed


if __name__ == "__main__":
    main()
