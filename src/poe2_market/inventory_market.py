"""Index anonymous offers locally. No network access during item evaluation."""
import contextlib
import gzip
import heapq
import json
import math
import re
import sqlite3
import tempfile
import time
import urllib.error
import urllib.request

from .favours_prices import PATH, URL, read_only

MARKET = PATH.with_name("inventory-market.sqlite3")
AGE = 86400
COLORS = ("red", "yellow", "green", "purple")
EDGES = (1, 3, 10)
BANDS = dict(zip(COLORS, zip((0, *EDGES), (*EDGES, None))))
ROLL = re.compile(r"\([+-]?\d+(?:\.\d+)?[-–][+-]?\d+(?:\.\d+)?\)")
NUM = re.compile(r"\d+(?:\.\d+)?")


def band(div):
    return sum(div >= edge for edge in EDGES)


def signature(mods):
    """Keep rolled values separate from displayed ranges. Ignore the order of affixes."""
    features = {}
    for tier, text in mods:
        for line in text.lower().splitlines():
            line = ROLL.sub("", line).strip()
            values = [float(v) for v in NUM.findall(line)]
            key = NUM.sub("#", line)
            if not values or not key:
                continue
            strength = 1 / (1 + .23 * (max(1, tier) - 1)) if tier else .45
            features[key] = [strength, sum(values) / len(values)]
    return features


def sync(url=URL, path=MARKET):
    etag = None
    if path.is_file():
        try:
            with read_only(path) as db:
                etag = db.execute("SELECT tag FROM metadata").fetchone()[0]
        except (sqlite3.Error, TypeError):
            pass
    req = urllib.request.Request(url.rsplit("/", 1)[0] + "/gear")
    if etag:
        req.add_header("If-None-Match", etag)
    try:
        response = urllib.request.urlopen(req, timeout=12)
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return
        raise
    with response, gzip.GzipFile(fileobj=response) as data:
        doc = json.loads(data.read(64 * 1024 * 1024))
        tag = response.headers["ETag"]
    write(doc, tag, path)


def write(doc, tag, path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".gear-", delete=False) as out:
        tmp = path.parent / out.name
    try:
        with contextlib.closing(sqlite3.connect(tmp)) as db:
            db.executescript("""
                CREATE TABLE metadata(league TEXT, tag TEXT);
                CREATE TABLE asks(base TEXT, rarity TEXT, corrupted INTEGER, stamp INTEGER,
                                  batch INTEGER, price REAL, stats TEXT, mods TEXT);
                CREATE INDEX exact ON asks(base,rarity,corrupted);
            """)
            db.execute("INSERT INTO metadata VALUES (?,?)", (doc["league"], tag))
            for group in doc["groups"].values():
                stamp = group["stamp"]
                if not 0 <= time.time() - stamp < AGE:
                    continue
                for base, rarity, corrupt, price, stats, mods in group["rows"]:
                    if (not isinstance(corrupt, bool) or not math.isfinite(price) or price <= 0
                            or len(stats) != 5 or not all(math.isfinite(x) for x in stats)):
                        continue
                    db.execute("INSERT INTO asks VALUES (?,?,?,?,?,?,?,?)",
                               (base.casefold(), rarity, corrupt, stamp, group["batch"], price,
                                json.dumps(stats), json.dumps(signature(mods), separators=(",", ":"))))
            if not db.execute("SELECT 1 FROM asks LIMIT 1").fetchone():
                raise ValueError("No current gear listings")
            db.commit()
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def economy(item, league):
    """Only price an unambiguous named item or exchange entry, never a rare by base."""
    if not PATH.exists() or item["unidentified"]:
        return
    unique = item["rarity"] == "Unique"
    if not unique and item["rarity"] in ("Rare", "Magic", "Normal"):
        return
    try:
        with read_only(PATH) as db:
            meta = db.execute("SELECT stamp,rates FROM metadata WHERE league=?", (league,)).fetchone()
            if not meta or not 0 <= time.time() - meta[0] < 7200:
                return
            if unique:
                rows = db.execute("SELECT unit_ex,variant FROM prices WHERE base=? AND name=? AND corrupted=? "
                                  "AND category LIKE 'Unique%'", (item["base"], item["name"], item["corrupted"])).fetchall()
            else:
                rows = db.execute("SELECT unit_ex,variant FROM prices WHERE base=? AND name='' AND category NOT LIKE 'Unique%'",
                                  (item["name"],)).fetchall()
            if len(rows) == 1 and not rows[0][1] and rows[0][0] and rows[0][0] > 0:
                return {"div": item.get("quantity", 1) * rows[0][0] / json.loads(meta[1])["divine"], "stamp": meta[0], "source": "poe.ninja"}
    except (sqlite3.Error, OSError, KeyError, TypeError, ValueError, ZeroDivisionError):
        return


def similarity(query, candidate, priority, stats, values):
    common = query.keys() & candidate.keys()
    if not common:
        return 0
    match = total = 0
    for key in query.keys() | candidate.keys():
        weight = priority.get(key, 1)
        total += weight
        if key in common:
            a, x = query[key]
            b, y = candidate[key]
            ratio = min(x, y) / max(x, y, 1)
            match += weight * (.35 + .3 * min(a, b) / max(a, b) + .35 * ratio)
    for x, y, weight in zip(stats, values, (5, 2, 2, 2, 2)):
        if x:
            total += weight
            match += weight * (min(x, y) / max(x, y)) ** 2
    return match / total


def comparable(item, league, priority, stats, path=None):
    path = path or MARKET
    if not path.exists():
        return {}
    query = signature((m["tier"], m["text"]) for m in item["mods"])
    if not query:
        return {}
    try:
        with read_only(path) as db:
            if not db.execute("SELECT 1 FROM metadata WHERE league=?", (league,)).fetchone():
                return {}
            candidates = db.execute(
                "SELECT price,stats,mods,batch,stamp FROM asks WHERE base=? AND rarity=? AND corrupted=? "
                "AND stamp BETWEEN ? AND ?", (item["base"].casefold(), item["rarity"].lower(), item["corrupted"],
                                             time.time() - AGE, time.time()))
            matches = []
            for price, values, raw, batch, stamp in candidates:
                features = json.loads(raw)
                if item["kind"] == "sceptres":
                    level, spirit = sceptre_stats(query)
                    other_level, other_spirit = sceptre_stats(features)
                    if level != other_level or abs(spirit - other_spirit) > 10:
                        continue
                similarity_score = similarity(query, features, priority, stats, json.loads(values))
                if similarity_score >= .42:
                    matches.append((similarity_score, price, batch, stamp))
    except (sqlite3.Error, OSError, TypeError, ValueError, KeyError):
        return {}
    closest = heapq.nlargest(11, matches, key=lambda x: x[0])
    result = {"matches": len(closest)}
    if len(closest) >= 5:
        # Lower third of nearest asking prices limits the influence of outliers.
        prices = sorted(row[1] for row in closest)
        result.update(div=prices[(len(prices)-1)//3], batch=closest[0][2], stamp=closest[0][3],
                      similarity=round(closest[0][0], 3), source="POE2FUN")
    return result


def sceptre_stats(features):
    return (features.get("+# to level of all minion skills", (0, 0))[1],
            features.get("#% increased spirit", (0, 0))[1])


if __name__ == "__main__":
    sync()
