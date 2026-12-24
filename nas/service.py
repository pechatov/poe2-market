"""Hourly price collection and a read-only snapshot API."""

import gzip
import json
import logging
import sqlite3
import threading
import time
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import gear
from collect import DATA, LEAGUE, collect

from poe2_market.poe2_prices import validate

log = logging.getLogger(__name__)

DB = DATA / "market.sqlite3"
PERIOD = 3600
SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY, league TEXT NOT NULL, stamp INTEGER NOT NULL,
    rates TEXT NOT NULL, counts TEXT NOT NULL, UNIQUE(league,stamp)
);
CREATE TABLE IF NOT EXISTS instruments (
    id INTEGER PRIMARY KEY, category TEXT, item_id TEXT, base TEXT, name TEXT,
    variant TEXT, corrupted INTEGER, UNIQUE(category,item_id,base,name,variant,corrupted)
);
CREATE TABLE IF NOT EXISTS price_history (
    batch INTEGER REFERENCES batches, instrument INTEGER REFERENCES instruments,
    listings INTEGER, unit_ex REAL, PRIMARY KEY(batch,instrument)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS latest (
    league TEXT PRIMARY KEY, batch INTEGER REFERENCES batches, body BLOB NOT NULL
);
CREATE VIEW IF NOT EXISTS current_prices AS
    SELECT b.league,b.stamp,i.*,p.listings,p.unit_ex FROM latest l
    JOIN batches b ON b.id=l.batch JOIN price_history p ON p.batch=b.id
    JOIN instruments i ON i.id=p.instrument;
"""


def publish(db, doc):
    validate(doc)
    body = gzip.compress(
        json.dumps(doc, separators=(",", ":"), allow_nan=False).encode(),
        compresslevel=4,
    )
    with db:
        batch = db.execute(
            "INSERT INTO batches(league,stamp,rates,counts) VALUES (?,?,?,?)",
            (
                doc["league"],
                doc["stamp"],
                json.dumps(doc["rates"]),
                json.dumps(doc["counts"]),
            ),
        ).lastrowid
        db.executemany(
            "INSERT OR IGNORE INTO instruments(category,item_id,base,name,variant,corrupted) VALUES (?,?,?,?,?,?)",
            (r[:6] for r in doc["rows"]),
        )
        index = {
            tuple(key): ident for ident, *key in db.execute("SELECT * FROM instruments")
        }
        db.executemany(
            "INSERT INTO price_history VALUES (?,?,?,?)",
            ((batch, index[tuple(r[:6])], *r[6:]) for r in doc["rows"]),
        )
        db.execute(
            "INSERT OR REPLACE INTO latest VALUES (?,?,?)", (doc["league"], batch, body)
        )
    return body


def current(db):
    return db.execute(
        "SELECT b.stamp,l.body FROM latest l JOIN batches b ON b.id=l.batch WHERE l.league=?",
        (LEAGUE,),
    ).fetchone()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/v1/gear":
            snapshot = self.server.gear
            if not snapshot:
                self.send_error(503)
                return
            tag, payload = snapshot
            if self.headers.get("If-None-Match") == f'"{tag}"':
                self.send_response(304)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("ETag", f'"{tag}"')
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if self.path not in ("/health", "/v1/prices"):
            self.send_error(404)
            return
        snapshot = self.server.snapshot
        stamp, body = snapshot or (0, None)
        age = time.time() - stamp
        if self.path == "/health":
            status = 200 if age < 2 * PERIOD else 503
            payload = json.dumps(
                {
                    "league": LEAGUE,
                    "updated": stamp,
                    "age_s": int(age) if stamp else None,
                    "interval_s": PERIOD,
                }
            ).encode()
        elif not body:
            self.send_error(503)
            return
        else:
            etag = f'"{stamp}"'
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.end_headers()
                return
            status = 200
            payload = body
        self.send_response(status)
        if self.path == "/v1/prices":
            self.send_header("ETag", etag)
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def main():
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    db = sqlite3.connect(DB)
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)
    server = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
    server.snapshot = current(db)
    server.gear = None
    threading.Thread(target=gear.run, args=(server,), daemon=True).start()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    while True:
        if server.snapshot:
            time.sleep(max(0, server.snapshot[0] + PERIOD - time.time()))
        try:
            doc = collect()
            body = publish(db, doc)
            server.snapshot = (doc["stamp"], body)
            log.info(
                "Updated %s: %d categories, %d prices",
                LEAGUE,
                len(doc["counts"]),
                len(doc["rows"]),
            )
        except Exception as exc:
            delay = 600
            if isinstance(exc, urllib.error.HTTPError):
                retry = exc.headers.get("Retry-After", "")
                if retry.isdigit():
                    delay = max(delay, int(retry))
            log.exception(
                "Refresh failed. Keeping previous batch, retry in %d s", delay
            )
            time.sleep(delay)


if __name__ == "__main__":
    main()
