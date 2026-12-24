"""Fetch complete category overviews and keep validator headers across restarts."""

import gzip
import hashlib
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from poe2_market.poe2_prices import EXCHANGE, GROUPS, positive, validate

log = logging.getLogger(__name__)

ROOT = "https://poe.ninja/poe2/api/economy/"
DATA = Path(os.getenv("DATA_DIR", "/data"))
LEAGUE = os.environ["POE_LEAGUE"]
AGENT = os.getenv("POE_AGENT", "PoE2-Favours/1.0 (private home market cache)")
CACHE = DATA / "http" / hashlib.sha256(LEAGUE.encode()).hexdigest()[:16]


def download(group):
    folder = "exchange/current" if group in EXCHANGE else "stash/current/item"
    url = (
        ROOT
        + folder
        + "/overview?"
        + urllib.parse.urlencode(
            {"league": LEAGUE, "type": group}, quote_via=urllib.parse.quote
        )
    )
    cache = CACHE / (group + ".json.gz")
    headers = {
        "User-Agent": AGENT,
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
    }
    previous = None
    if cache.exists():
        try:
            previous = json.loads(gzip.decompress(cache.read_bytes()))
            if time.time() - cache.stat().st_mtime < 600:
                return previous["data"]
            if previous.get("etag"):
                headers["If-None-Match"] = previous["etag"]
        except (ValueError, KeyError, OSError, EOFError):
            previous = None
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, headers=headers), timeout=20
        ) as response:
            raw = response.read()
            if response.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            data = json.loads(raw)
            etag = response.headers.get("ETag")
    except urllib.error.HTTPError as exc:
        if exc.code == 304 and previous:
            cache.touch()
            return previous["data"]
        raise
    if not isinstance(data.get("lines"), list) or not data.get("core", {}).get(
        "primary"
    ):
        raise ValueError(f"Invalid {group} response")
    if previous and previous["data"]["lines"] and not data["lines"]:
        raise ValueError(f"Unexpected empty {group}")
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(".tmp")
    tmp.write_bytes(
        gzip.compress(
            json.dumps({"data": data, "etag": etag}, separators=(",", ":")).encode(),
            compresslevel=3,
        )
    )
    tmp.replace(cache)
    return data


def collect():
    feeds = {}
    for group in GROUPS:
        try:
            feeds[group] = download(group)
        except Exception:
            log.error("Cannot refresh %s", group)
            raise
        time.sleep(0.4)
    return normalize(feeds)


def normalize(feeds):
    core = feeds["Currency"]["core"]
    units = {**core["rates"], core["primary"]: 1}
    rates = {k: units["exalted"] / v for k, v in units.items() if positive(v)}
    rates.update(
        {
            r["id"]: r["primaryValue"] * rates[core["primary"]]
            for r in feeds["Currency"]["lines"]
            if r["id"] not in units and positive(r.get("primaryValue"))
        }
    )
    rows = []
    counts = {}
    for group in GROUPS:
        feed = feeds[group]
        factor = rates[feed["core"]["primary"]]
        before = len(rows)
        if group in EXCHANGE:
            names = {entry["id"]: entry["name"] for entry in feed["items"]}
            if group == "Currency":
                names.update(
                    {
                        entry["id"]: entry["name"]
                        for entry in core["items"]
                        if entry["id"] in units
                    }
                )
            quotes = {entry["id"]: entry.get("primaryValue") for entry in feed["lines"]}
            if not quotes.keys() <= names.keys() or len(quotes) != len(feed["lines"]):
                raise ValueError(f"Unmatched exchange ids in {group}")
            for ident, base in names.items():
                raw = quotes.get(ident)
                value = raw * factor if positive(raw) else None
                if group == "Currency" and ident in units:
                    value = rates[ident]
                rows.append((group, ident, base, "", "", 0, None, value))
        else:
            for item in feed["lines"]:
                raw = item.get("primaryValue")
                value = raw * factor if positive(raw) else None
                rows.append(
                    (
                        group,
                        str(item["id"]),
                        item.get("baseType") or "",
                        item["name"],
                        item.get("variant") or "",
                        int(bool(item.get("corrupted"))),
                        item.get("listingCount"),
                        value,
                    )
                )
        counts[group] = len(rows) - before
    doc = {
        "version": 1,
        "league": LEAGUE,
        "stamp": int(time.time()),
        "counts": counts,
        "rates": rates,
        "rows": rows,
    }
    validate(doc)
    return doc


if __name__ == "__main__":
    doc = collect()
    print(doc["counts"], len(doc["rows"]))
