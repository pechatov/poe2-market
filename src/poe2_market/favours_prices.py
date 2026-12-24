"""Read the client snapshot and replace it only after a complete sync."""

import contextlib
import gzip
import json
import logging
import os
import sqlite3
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from .poe2_prices import EXCHANGE, GROUPS, TABLE, positive, validate

log = logging.getLogger(__name__)
PATH = (
    Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    / "exile-ui/favours-prices.sqlite3"
)
LOCAL_URL = Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local/share")) / "exile-ui/integration/prices.url"
URL = os.environ.get("POE_PRICES_URL") or (
    LOCAL_URL.read_text().strip() if LOCAL_URL.is_file() else "http://127.0.0.1:30126/v1/prices"
)
MAX_AGE = 7200


def read_only(path):
    return contextlib.closing(
        sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0.15
        )
    )


def write_snapshot(doc, path):
    validate(doc)
    if doc["stamp"] > time.time() + 300:
        raise ValueError("Future snapshot")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".prices-", delete=False
    ) as tmp:
        name = Path(tmp.name)
    try:
        with contextlib.closing(sqlite3.connect(name)) as db:
            db.executescript(TABLE)
            db.execute(
                "INSERT INTO metadata VALUES (?,?,?,?)",
                (
                    doc["league"],
                    doc["stamp"],
                    json.dumps(doc["rates"]),
                    json.dumps(doc["counts"]),
                ),
            )
            db.executemany("INSERT INTO prices VALUES (?,?,?,?,?,?,?,?)", doc["rows"])
            db.commit()
            if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise ValueError("New price database failed verification")
        name.replace(path)
    finally:
        name.unlink(missing_ok=True)


def current_stamp(path):
    if path.exists():
        try:
            with read_only(path) as db:
                stamp, counts = db.execute(
                    "SELECT stamp,counts FROM metadata"
                ).fetchone()
                if sum(json.loads(counts).values()) == db.execute(
                    "SELECT count(*) FROM prices"
                ).fetchone()[0] and db.execute("PRAGMA quick_check").fetchone() == (
                    "ok",
                ):
                    return stamp
        except (sqlite3.Error, OSError, TypeError, ValueError, AttributeError):
            log.warning("Replacing unreadable price snapshot")
    return 0


def sync(path=None, url=None):
    path = PATH if path is None else path
    url = URL if url is None else url
    old = current_stamp(path)
    headers = {"Accept-Encoding": "gzip"}
    if old:
        headers["If-None-Match"] = f'"{old}"'
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(urllib.request.Request(url, headers=headers), timeout=12) as r:
            if r.status != 200 or r.headers.get("Content-Encoding") != "gzip":
                raise ValueError("Unexpected market response")
            with gzip.GzipFile(fileobj=r) as stream:
                raw = stream.read(16 * 1024 * 1024 + 1)
            if len(raw) > 16 * 1024 * 1024:
                raise ValueError("Oversized price snapshot")
            doc = json.loads(raw)
    except urllib.error.HTTPError as exc:
        if exc.code == 304 and old:
            if time.time() - old > MAX_AGE:
                raise RuntimeError(
                    "The NAS has not published a fresh snapshot in two hours"
                ) from exc
            return False
        raise
    if doc["stamp"] < old:
        raise ValueError("Refusing to roll back market prices")
    write_snapshot(doc, path)
    print(
        f"{doc['league']}: {len(doc['rows'])} prices, {len(doc['counts'])} categories at {doc['stamp']}"
    )
    return True


def key(base, name):
    return (base.strip().casefold(), name.strip().casefold())


class PriceBook:
    def __init__(self, league):
        self.prices = {}
        self.rates = {}
        self.stamp = 0
        self.version = None
        try:
            if not PATH.exists():
                return
            self.version = PATH.stat().st_mtime_ns
            with read_only(PATH) as db:
                row = db.execute(
                    "SELECT stamp,rates,counts FROM metadata WHERE league=?", (league,)
                ).fetchone()
                if not row:
                    return
                stamp, raw, counts = row
                rates = json.loads(raw)
                if not all(
                    positive(rates[k]) for k in ("exalted", "chaos", "divine")
                ) or not positive(stamp):
                    raise ValueError("Bad rates")
                records = db.execute(
                    "SELECT category,base,name,variant,unit_ex FROM prices"
                ).fetchall()
                groups = json.loads(counts)
                if set(groups) != set(GROUPS) or len(records) != sum(groups.values()):
                    raise ValueError("Incomplete snapshot")
                unique = {}
                for category, base, name, variant, price in records:
                    # The scanner does not know a tablet's rarity or an item's variant.
                    item = key(base, name)
                    if (
                        item in unique
                        or variant
                        or category == "PrecursorTablets"
                        or not positive(price)
                    ):
                        unique[item] = None
                    else:
                        unique[item] = price
                self.prices = unique
                self.rates = rates
                self.stamp = stamp
        except (
            OSError,
            sqlite3.Error,
            KeyError,
            TypeError,
            ValueError,
            AttributeError,
        ):
            log.warning("Price database unavailable. Using market fallback.")

    def changed(self):
        try:
            return PATH.stat().st_mtime_ns != self.version
        except OSError:
            return False

    def lookup(self, base, name):
        return self.prices.get(key(base, name))


def _write_json(dest, payload, prefix):
    data = json.dumps(payload)
    with tempfile.NamedTemporaryFile(
        mode="w", dir=dest.parent, prefix=prefix, delete=False
    ) as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.close()
            name.replace(dest)
        finally:
            name.unlink(missing_ok=True)


def export_stash(path=None):
    """Write the three Stash Ninja currencies in chaos, exalted, divine order."""
    path = PATH if path is None else path
    dest = path.with_name("stash-runes.json")
    if dest.exists() and dest.stat().st_mtime_ns >= path.stat().st_mtime_ns:
        return
    with read_only(path) as db:
        league, stamp, raw_rates = db.execute(
            "SELECT league, stamp, rates FROM metadata"
        ).fetchone()
        rates = json.loads(raw_rates)
        prices = {
            item_id: [f"{ex / rate:.9f}" for rate in (rates["chaos"], 1, rates["divine"])]
            for item_id, ex in db.execute(
                "SELECT item_id, unit_ex FROM prices WHERE unit_ex > 0 "
                "AND category IN ('Runes', 'SoulCores', 'Idols', 'Abyss')"
            )
        }
    _write_json(dest, {"league": league, "stamp": stamp, "prices": prices}, ".stash-")


def export_runeshape(path=None):
    """Write exchange item prices in Exalted Orbs keyed by lowercased item name."""
    path = PATH if path is None else path
    dest = path.with_name("runeshape-prices.json")
    if dest.exists() and dest.stat().st_mtime_ns >= path.stat().st_mtime_ns:
        return
    placeholders = ",".join("?" * len(EXCHANGE))
    with read_only(path) as db:
        league, stamp = db.execute(
            "SELECT league, stamp FROM metadata"
        ).fetchone()
        prices = {}
        ambiguous = set()
        for base, ex in db.execute(
            f"SELECT base, unit_ex FROM prices WHERE unit_ex > 0 AND name = '' "
            f"AND variant = '' AND category IN ({placeholders})",
            EXCHANGE,
        ):
            item = base.strip().casefold()
            if not item or not positive(ex):
                continue
            if item in prices:
                if prices[item] != ex:
                    ambiguous.add(item)
            else:
                prices[item] = ex
    for item in ambiguous:
        prices.pop(item, None)
    formatted = {item: f"{ex:.9f}" for item, ex in prices.items()}
    _write_json(
        dest,
        {"league": league, "stamp": stamp, "prices": formatted},
        ".runeshape-",
    )


def sync_and_export():
    try:
        sync()
    finally:
        if PATH.is_file():
            export_stash()
            export_runeshape()


if __name__ == "__main__":
    sync_and_export()
