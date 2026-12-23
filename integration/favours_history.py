"""Local observations of Ritual rewards, grouped by league and shop roll."""

import logging
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Summary:
    items: int
    priced: int
    total: float
    rolls: int = 1
    priced_rolls: int = 1

    @property
    def average(self):
        return self.total / self.priced if self.priced else None

    @property
    def per_roll(self):
        return self.total / self.priced_rolls if self.priced_rolls else None


def summarize(offers):
    values = [o.total_ex for o in offers if o.total_ex is not None]
    return Summary(len(offers), len(values), sum(values), 1, int(bool(values)))


SCHEMA = """
CREATE TABLE IF NOT EXISTS rolls (
    id INTEGER PRIMARY KEY,
    league TEXT NOT NULL,
    seen_utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS by_league ON rolls(league, id);
CREATE TABLE IF NOT EXISTS scans (
    id INTEGER PRIMARY KEY, roll_id INTEGER REFERENCES rolls(id),
    league TEXT NOT NULL, started_utc TEXT NOT NULL,
    elapsed_s REAL NOT NULL, outcome TEXT NOT NULL,
    items INTEGER NOT NULL, priced INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS scan_average ON scans(league,outcome,elapsed_s);
CREATE TABLE IF NOT EXISTS offers (
    roll_id INTEGER REFERENCES rolls(id),
    x INTEGER, y INTEGER, width INTEGER, height INTEGER,
    base TEXT, name TEXT, item_class TEXT, quantity INTEGER,
    unit_ex REAL, total_ex REAL GENERATED ALWAYS AS (unit_ex * quantity) STORED,
    source TEXT, sellers INTEGER, cached INTEGER, status TEXT,
    divine_ex REAL, chaos_ex REAL, updated_utc TEXT,
    PRIMARY KEY(roll_id, x, y)
);
CREATE VIEW IF NOT EXISTS observations AS
    SELECT r.league, r.seen_utc, o.*
    FROM rolls r JOIN offers o ON o.roll_id=r.id;
CREATE VIEW IF NOT EXISTS roll_stats AS
    SELECT league, seen_utc, roll_id, count(*) AS items, count(total_ex) AS priced,
           sum(total_ex) AS total_ex, avg(total_ex) AS avg_ex
    FROM observations GROUP BY roll_id;
"""


COLUMNS = (
    "roll_id",
    "x",
    "y",
    "width",
    "height",
    "base",
    "name",
    "item_class",
    "quantity",
    "unit_ex",
    "source",
    "sellers",
    "cached",
    "status",
    "divine_ex",
    "chaos_ex",
)


def footprint(row):
    return {
        (x, y)
        for x in range(row["x"], row["x"] + row["width"])
        for y in range(row["y"], row["y"] + row["height"])
    }


def same_roll(previous, offers):
    # Purchases may leave holes. A newly occupied cell or a different known
    # reward in the same position indicates a fresh selection.
    cells = {pos: row for row in previous for pos in footprint(row)}
    for offer in offers:
        if not offer.cells <= cells.keys():
            return False
        if not offer.base:
            continue
        for pos in offer.cells:
            old = cells[pos]
            if not old["base"]:
                continue
            if (old["x"], old["y"], old["base"], old["name"]) != (
                offer.x,
                offer.y,
                offer.base,
                offer.name,
            ):
                return False
            if old["quantity"] and offer.count and old["quantity"] != offer.count:
                return False
    return True


class History:
    def __init__(self, path):
        self.path = path
        self.db = None
        self.failed = False

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None

    def connect(self):
        if self.db is None:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.path.touch(mode=0o600, exist_ok=True)
            self.db = sqlite3.connect(self.path, timeout=0.15)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.executescript(SCHEMA)
        return self.db

    def scan_times(self, league, entry=None):
        try:
            db = self.connect()
            with db:
                if entry:
                    db.execute(
                        """INSERT INTO scans
                        (league,roll_id,started_utc,elapsed_s,outcome,items,priced)
                        VALUES (?,?,?,?,?,?,?)""",
                        (league, *entry),
                    )
                return tuple(
                    db.execute(
                        """SELECT avg(elapsed_s),count(*) FROM scans
                    WHERE league=? AND outcome='complete'""",
                        (league,),
                    ).fetchone()
                )
        except (sqlite3.Error, OSError):
            log.exception("Cannot read or record Favours timing")
            self.close()
            return None, 0

    def record(self, roll, league, offers, rates):
        if not offers:
            return roll, None
        try:
            self.connect()
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                result = self._record(roll, league, offers, rates)
            self.failed = False
            return result
        except (OSError, sqlite3.Error):
            if not self.failed:
                log.exception("Cannot record Favours history")
            self.failed = True
            self.close()
            return roll, None

    def _record(self, roll, league, offers, rates):
        db = self.db
        now = datetime.now(UTC).isoformat(timespec="seconds")
        first = roll is None
        if first:
            roll = db.execute(
                "SELECT max(id) FROM rolls WHERE league=?", (league,)
            ).fetchone()[0]
        previous = db.execute(
            "SELECT * FROM offers WHERE roll_id=?", (roll,)
        ).fetchall()
        if first and not same_roll(previous, offers):
            roll = db.execute(
                "INSERT INTO rolls(league,seen_utc) VALUES (?,?)", (league, now)
            ).lastrowid
            previous = []

        # Ctrl+C can replace several unidentified cells with one item.
        # Retain rewards already purchased when only a subset is visible.
        old_by_slot = {(r["x"], r["y"]): r for r in previous}
        for o in offers:
            slot = o.x, o.y
            old = old_by_slot.get(slot)
            if not o.base and any(
                o.cells & footprint(r) for r in previous if r["base"]
            ):
                continue
            for x, y in (o.cells & old_by_slot.keys()) - {slot}:
                db.execute(
                    "DELETE FROM offers WHERE roll_id=? AND x=? AND y=?", (roll, x, y)
                )
            quantity = (o.count or None) if o.base else None
            if old and (old["base"], old["name"]) == (o.base, o.name):
                quantity = quantity or old["quantity"]
                # A rescan starts with cached or pending quotes. Keep the last
                # confirmed value until its replacement is available.
                if (
                    old["unit_ex"] is not None
                    and o.source != "empty"
                    and (
                        o.price is None
                        or (
                            o.cached
                            and not old["cached"]
                            and old["quantity"] == quantity
                        )
                    )
                ):
                    continue
            data = (
                roll,
                o.x,
                o.y,
                o.w,
                o.h,
                o.base,
                o.name,
                o.group,
                quantity,
                o.price,
                o.quote_source if o.cached else o.source,
                o.sellers,
                int(o.cached),
                o.source,
                rates.get("divine"),
                rates.get("chaos"),
            )
            if old and data == tuple(old[key] for key in COLUMNS):
                continue
            db.execute(
                f"""
                INSERT OR REPLACE INTO offers ({",".join(COLUMNS)},updated_utc)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (*data, now),
            )
        stats = db.execute(
            """
            SELECT sum(items), sum(priced), coalesce(sum(total_ex),0), count(*), count(total_ex)
            FROM roll_stats WHERE league=?
            """,
            (league,),
        ).fetchone()
        return roll, Summary(*stats)
