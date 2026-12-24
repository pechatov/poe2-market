"""POE2FUN comparables for offline appraisal. No character data or trade cookies."""
from datetime import datetime
import gzip
import hashlib
import io
import json
import logging
import math
import time
import urllib.parse
import urllib.request

from collect import AGENT, DATA, LEAGUE

log = logging.getLogger(__name__)
ENDPOINT = "https://poe2fun.com/api/mcp"
FOLDER = DATA / "gear" / hashlib.sha256(LEAGUE.encode()).hexdigest()[:16]
MAX_AGE = 24 * 3600
LIMIT = 24 * 1024 * 1024


def unpack(raw):
    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as src:
        text = src.read(LIMIT + 1)
    if len(text) > LIMIT:
        raise ValueError("Oversize gear file")
    return json.loads(text)


def fetch(url, body=None):
    headers = {"User-Agent": AGENT, "Accept-Encoding": "gzip"}
    if body:
        headers.update({"Accept": "application/json, text/event-stream", "Content-Type": "application/json"})
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=35) as res:
        data = res.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ValueError("Oversize download")
        if body and res.headers.get("Content-Encoding") == "gzip":
            return gzip.decompress(data)
        return data


def call(name, **args):
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": name, "arguments": args}}
    result = json.loads(fetch(ENDPOINT, json.dumps(payload).encode()))["result"]
    doc = json.loads(result["content"][0]["text"])
    if doc["season"] != LEAGUE or doc.get("sample"):
        raise ValueError("Wrong league or demo data")
    return doc


def compact(item):
    price = item.get("price")
    if (not isinstance(price, (int, float)) or not math.isfinite(price) or price <= 0
            or item.get("rarity") not in ("rare", "magic") or not item.get("base")):
        return
    values = item.get("values") or {}
    stats = [values.get(k) or 0 for k in ("dps", "pdps", "energyShield", "armour", "evasion")]
    mods = []
    for m in item["explicitMods"]:
        tier = m.get("tier")
        if not isinstance(tier, int) or tier < 1:
            tier = None
        mods.append([tier, m["text"]])
    if mods:
        return [item["base"], item["rarity"], item.get("corrupted"), price, stats, mods]


def category(name, batch):
    doc = call("gear_price_estimate", category=name, batchId=batch)
    if doc["batchId"] != batch or doc["category"] != name or doc["currency"] != "divine":
        raise ValueError("Unexpected category metadata")
    rows = {}
    for part in doc["datasets"]:
        url = urllib.parse.urlsplit(part["url"])
        if url.scheme != "https" or not (url.hostname or "").endswith(".aliyuncs.com"):
            raise ValueError("Unexpected download host")
        raw = fetch(part["url"])
        if len(raw) != part["bytes"] or hashlib.sha256(raw).hexdigest() != part["sha256"]:
            raise ValueError("Bad gear checksum")
        data = unpack(raw)
        if (data["season"] != LEAGUE or data["category"] != name or data["batchId"] != batch
                or data["currency"] != "divine" or data["schemaVersion"] != 1
                or len(data["items"]) != part["records"]):
            raise ValueError("Invalid gear file")
        for item in data["items"]:
            row = compact(item)
            if row:
                rows[item["id"]] = row
    if not rows:
        raise ValueError("No usable items")
    return {"batch": batch, "stamp": int(datetime.fromisoformat(doc["asOf"]).timestamp()),
            "rows": list(rows.values())}


def snapshot():
    # Use the last complete file for each category if another category is late.
    groups = {}
    for path in sorted(FOLDER.glob("*.gz"), reverse=True):
        if time.time() - path.stat().st_mtime > 3 * MAX_AGE:
            path.unlink(missing_ok=True)
            continue
        name = path.stem.split("-", 1)[1]
        if name in groups:
            continue
        try:
            raw = path.read_bytes()
            data = unpack(raw)
            if 0 <= time.time() - data["stamp"] < MAX_AGE:
                groups[name] = gzip.decompress(raw)
        except (OSError, ValueError, KeyError, EOFError):
            log.warning("Invalid saved file %s", name)
    if groups:
        body = b'{"league":' + json.dumps(LEAGUE).encode() + b',"groups":{' + b','.join(
            json.dumps(k).encode() + b':' + v for k, v in sorted(groups.items())) + b'}}'
        return hashlib.sha256(body).hexdigest()[:20], gzip.compress(body, compresslevel=3)


def refresh(server):
    catalog = call("gear_catalog")
    batch = catalog["batchId"]
    order = ["[Sceptre]", "Dagger", "Ring", "[Wand]", "[Bow]", "Boots"]
    names = sorted(catalog["categories"], key=lambda k: order.index(k) if k in order else len(order))
    updated = 0
    for name in names:
        if not name or len(name) > 80 or any(c in name for c in "/\\."):
            continue
        dest = FOLDER / f"{int(batch):012d}-{name}.gz"
        if dest.exists():
            continue
        time.sleep(3)
        try:
            data = category(name, batch)
            tmp = dest.with_suffix(".tmp")
            tmp.write_bytes(gzip.compress(json.dumps(data, separators=(",", ":"), allow_nan=False).encode(), 4))
            tmp.replace(dest)
            updated += 1
            log.info("Gear %s, %s: %d listings", batch, name, len(data["rows"]))
            if updated in (2, 7, 15):
                server.gear = snapshot()
        except Exception as exc:
            # Signed download URLs must never go into logs.
            log.warning("Gear %s unavailable (%s)", name, type(exc).__name__)
            if getattr(exc, "code", 0) == 429:
                break
    server.gear = snapshot()


def run(server):
    while True:
        try:
            FOLDER.mkdir(parents=True, exist_ok=True)
            server.gear = snapshot()
            refresh(server)
        except Exception as exc:
            log.warning("Gear refresh failed (%s)", type(exc).__name__)
        time.sleep(3600 if server.gear else 900)
