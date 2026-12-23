"""Read exchange quotes and comparable public listings for PoE2 ritual rewards."""

import hashlib
import html
import io
import json
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time
from collections import defaultdict
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from statistics import median
from urllib.parse import quote

import requests
from favours_prices import MAX_AGE, PriceBook
from PIL import Image

log = logging.getLogger(__name__)
CACHE = Path(os.getenv("XDG_CACHE_HOME", Path.home() / ".cache")) / "exile-ui/favours"
CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
DAY = 86400
RATE_TTL = 300
BASES = "https://repoe-fork.github.io/poe2/base_items.json"
UNIQUES = "https://poe2db.tw/us/Unique_item"
ART = "https://cdn.poe2db.tw/image/"
NINJA = "https://poe.ninja/poe2/api/economy/exchange/current/overview"
FEEDS = [
    "Currency",
    "Ritual",
    "Essences",
    "Fragments",
    "Abyss",
    "Delirium",
    "Breach",
    "Verisium",
    "Expedition",
    "Runes",
    "SoulCores",
    "Idols",
    "UncutGems",
    "LineageSupportGems",
    "Forgemarks",
]


def cached(file, ttl, download):
    path = CACHE / file
    try:
        previous = json.loads(path.read_text())
        if time.time() - path.stat().st_mtime < ttl:
            return previous
    except (OSError, ValueError):
        previous = None
    try:
        result = download()
    except (OSError, ValueError, RuntimeError, TimeoutError):
        if previous and time.time() - path.stat().st_mtime < (
            ttl * 2 if ttl < DAY else 90 * DAY
        ):
            log.warning("Using cached %s", file)
            return previous
        raise
    save_json(path, result)
    return result


def save_json(path, value):
    tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False))
    tmp.replace(path)


def quote_path(league, base, name):
    key = hashlib.sha256(json.dumps([league, base, name]).encode()).hexdigest()
    return CACHE / ("quote-" + key + ".json")


def positive(value):
    return isinstance(value, (float, int)) and math.isfinite(value) and value > 0


def get(url, **params):
    response = requests.get(url, params=params, timeout=(4, 12))
    response.raise_for_status()
    return response


class TradeWait(RuntimeError):
    """Wait for the trade limit or a short connection backoff."""

    def __init__(self, until):
        super().__init__("Trade temporarily paused")
        self.until = until


class TradeError(RuntimeError):
    """A trade response error safe to include in the log."""

    def __init__(self, status):
        super().__init__(f"Trade HTTP {status}")
        self.status = status


class Trade:
    """Use the installed WebKit session bridge. No cookie handling in the overlay."""

    def __init__(self):
        self.lock = threading.Condition()
        self.pending = {}
        self.policy = {}
        self.capacity = {}
        self.active = defaultdict(int)
        self.proc = None
        self.serial = 0
        self.next = defaultdict(float)
        self.auth_error = None
        self.pause = CACHE / "trade-pause"
        try:
            self.next["all"] = float(self.pause.read_text())
        except (ValueError, OSError):
            pass

    def close(self):
        with self.lock:
            proc, self.proc = self.proc, None
            self._disconnect()
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdin.close()

    def _disconnect(self):
        for reply in self.pending.values():
            reply.set_exception(ConnectionError("trade bridge disconnected"))
        self.pending.clear()
        self.lock.notify_all()

    def _read(self, proc):
        # WebKit can finish the second fetch first. Only this reader owns stdout.
        try:
            with proc.stdout:
                for line in proc.stdout:
                    response = json.loads(line)
                    with self.lock:
                        if self.proc is not proc:
                            return
                        reply = self.pending.pop(response["id"], None)
                        if reply is not None:
                            reply.set_result(response)
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("Trade bridge interrupted")
        finally:
            with self.lock:
                if self.proc is proc:
                    self._disconnect()
                    self.proc = None
            proc.stdin.close()
            if proc.poll() is None:
                proc.terminate()
            proc.wait()

    def limits(self, category, status, headers):
        now = time.time()
        h = {k.lower(): v for k, v in headers}
        policy = h.get("x-rate-limit-policy") or category
        self.policy[category] = policy
        free = []
        # Leave headroom for manual Exiled Exchange queries on the same IP.
        for rule in h.get("x-rate-limit-rules", "ip").lower().split(","):
            key = "x-rate-limit-" + rule.strip()
            for limit, state in zip(
                h.get(key, "").split(","), h.get(key + "-state", "").split(",")
            ):
                if not limit or not state:
                    continue
                try:
                    maximum, window, _ = map(int, limit.split(":"))
                    used, _, penalty = map(int, state.split(":"))
                except ValueError:
                    self.next[policy] = max(self.next[policy], now + 60)
                    free.append(0)
                    continue
                remaining = max(1, maximum - 1) - used
                free.append(remaining)
                if penalty or remaining <= 0:
                    self.next[policy] = max(
                        self.next[policy], now + max(penalty, window) + 1
                    )
        # Never launch a second request on the same budget until the server
        # has reported enough room. In-flight requests count against it.
        self.capacity[policy] = max(1, min(free, default=1))
        if os.getenv("FAVOURS_TRADE_TRACE") == "1":
            log.info(
                "Trade %s HTTP %s, active=%d, remaining=%s, pause=%.1fs",
                category,
                status,
                sum(self.active.values()),
                free,
                max(0, self.next[policy] - now),
            )
        if now >= self.next["all"]:
            self.auth_error = None
        if status in (401, 403):
            self.auth_error = status
        if status in (401, 403, 429) or (status >= 500 and "retry-after" in h):
            retry = h.get("retry-after", "")
            self.next["all"] = max(
                self.next["all"], now + (int(retry) + 2 if retry.isdigit() else 120)
            )
        until = max(self.next.values(), default=0)
        if until > now + 15:
            try:
                self.pause.write_text(str(until))
            except OSError:
                log.warning("Cannot persist trade cooldown")

    def _reserve(self, category, frame):
        with self.lock:
            while True:
                if frame is not None and not frame.exists():
                    raise TradeWait(time.time())
                policy = self.policy.get(category, category)
                until = max(self.next["all"], self.next[policy])
                delay = until - time.time()
                if delay > 0 and self.auth_error:
                    raise TradeError(self.auth_error)
                if delay > 14:
                    raise TradeWait(until)
                used = sum(
                    n for k, n in self.active.items() if self.policy.get(k, k) == policy
                )
                if delay <= 0 and used < self.capacity.get(policy, 1):
                    self.active[category] += 1
                    return
                self.lock.wait(timeout=0.25)

    def request(self, path, body=None, frame=None):
        category = path.split("/")[0]
        for attempt in range(2):
            self._reserve(category, frame)
            try:
                return self._send(category, path, body)
            except (FileNotFoundError, PermissionError):
                raise
            except (OSError, ValueError) as exc:
                with self.lock:
                    if not self.pending:
                        self.close()
                    log.warning(
                        "Trade %s failed (%s), attempt %d",
                        category,
                        type(exc).__name__,
                        attempt + 1,
                    )
                    if attempt:
                        self.next["all"] = max(self.next["all"], time.time() + 20)
                        raise TradeWait(self.next["all"]) from exc
            finally:
                with self.lock:
                    self.active[category] -= 1
                    self.lock.notify_all()
            time.sleep(1)

    def _dispatch(self, path, body):
        if self.proc is None:
            exe = (
                shutil.which("poe-overlay-web")
                or Path.home() / ".local/bin/poe-overlay-web"
            )
            self.proc = subprocess.Popen(
                [exe, "--bridge", "--parent-pid", str(os.getpid())],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
            threading.Thread(
                target=self._read, args=(self.proc,), daemon=True, name="trade-replies"
            ).start()
        self.serial += 1
        req = {
            "id": self.serial,
            "method": "POST" if body else "GET",
            "path": "/api/trade2/" + path,
            "timeout_ms": 14000,
        }
        if body:
            req["body"] = json.dumps(body)
        reply = Future()
        self.pending[self.serial] = reply
        try:
            self.proc.stdin.write(json.dumps(req) + "\n")
            self.proc.stdin.flush()
        except OSError:
            self.pending.pop(self.serial, None)
            raise
        return self.serial, reply

    def _send(self, category, path, body):
        with self.lock:
            # Another response may have imposed a pause between reservation and dispatch.
            until = max(
                self.next["all"], self.next[self.policy.get(category, category)]
            )
            if until > time.time():
                if self.auth_error:
                    raise TradeError(self.auth_error)
                raise TradeWait(until)
            ident, reply = self._dispatch(path, body)
        try:
            response = reply.result(timeout=22)
        finally:
            with self.lock:
                self.pending.pop(ident, None)
        status = response["status"]
        with self.lock:
            self.limits(category, status, response.get("headers", []))
            if status == 429 or status >= 500 and self.next["all"] > time.time():
                raise TradeWait(self.next["all"])
        if status in (0, 408) or status >= 500:
            raise ConnectionError(f"Trade HTTP {status}")
        if status != 200:
            raise TradeError(status)
        payload = json.loads(response["body"])
        if not isinstance(payload, dict) or not isinstance(payload.get("result"), list):
            raise ConnectionError("invalid trade reply")
        return payload

    def prices(self, league, base, name, frame=None):
        # One fresh search per distinct item on each visit. The UI reads the
        # previous file independently while the bridge is fetching listings.
        query = {
            "status": {"option": "online"},
            "type": base,
            "stats": [{"type": "and", "filters": []}],
        }
        if name:
            query["name"] = name
        else:
            query["filters"] = {
                "type_filters": {"filters": {"rarity": {"option": "nonunique"}}}
            }
        data = self.request(
            "search/poe2/" + quote(league, safe=""),
            {"query": query, "sort": {"price": "asc"}},
            frame=frame,
        )
        ids = data["result"][:10]
        if not ids:
            if frame is None or frame.exists():
                save_json(quote_path(league, base, name), [])
            return []
        path = (
            "fetch/"
            + ",".join(ids)
            + "?query="
            + quote(data["id"], safe="")
            + "&realm=poe2"
        )
        rows = self.request(path, frame=frame)["result"]
        sellers, prices = set(), []
        for row in rows:
            if not row:
                continue
            item, listing = row["item"], row["listing"]
            if name and item.get("name") != name:
                continue
            if item.get("baseType", item.get("typeLine")) != base or item.get(
                "mirrored"
            ):
                continue
            seller = listing.get("account", {}).get("name")
            price = listing.get("price") or {}
            if (
                seller
                and seller in sellers
                or not price.get("currency")
                or not positive(price.get("amount"))
            ):
                continue
            sellers.add(seller)
            prices.append([price["currency"], price["amount"]])
        if frame is None or frame.exists():
            save_json(quote_path(league, base, name), prices)
        return prices


def icon_path(url):
    return CACHE / (hashlib.sha256(url.encode()).hexdigest() + ".webp")


def icon(url):
    path = icon_path(url)
    if path.is_file():
        return
    if not url.startswith((ART, "https://web.poecdn.com/gen/image/")):
        return
    try:
        content = get(url).content
        with Image.open(io.BytesIO(content)) as im:
            im.verify()
        temp = path.with_suffix(".tmp")
        temp.write_bytes(content)
        temp.replace(path)
    except (OSError, ValueError):
        pass
    finally:
        time.sleep(0.20)


def uniques():
    records = []
    for card in get(UNIQUES).text.split('<a class="UniqueItems UniqueItem"')[1:]:
        m = re.search(
            r'src="([^"]+)".*?class="uniqueName">([^<]+)</span>\s*<span class="uniqueTypeLine">([^<]+)</span>',
            card[:1400],
            re.DOTALL,
        )
        if m:
            records.append(tuple(map(html.unescape, m.groups())))
    if len(records) < 100:
        raise ValueError("unrecognised unique catalogue")
    return records


def catalogue(trade):
    bases = cached("base_items.json", 7 * DAY, lambda: get(BASES).json())
    try:
        items = cached("trade-items.json", 7 * DAY, lambda: trade.request("data/items"))
        types = {
            row["type"]
            for group in items["result"]
            for row in group["entries"]
            if "type" in row
        }
    except (ValueError, RuntimeError, OSError):
        types = None
    rows, sizes = [], {}
    for entry in bases.values():
        name = entry["name"]
        if not name or entry["release_state"] != "released" or name.startswith("["):
            continue
        w, h = entry["inventory_width"], entry["inventory_height"]
        sizes.setdefault(name, (w, h))
        art = (entry.get("visual_identity") or {}).get("dds_file")
        group = entry["item_class"]
        if (
            not art
            or (types and name not in types)
            or not (1 <= w <= 2 and 1 <= h <= 4)
        ):
            continue
        if "Skill Gem" in group or group in (
            "QuestItem",
            "HiddenItem",
            "Microtransaction",
        ):
            continue
        rows.append((ART + art.removesuffix(".dds") + ".webp", name, "", w, h, group))
    try:
        records = cached("uniques-v2.json", 7 * DAY, uniques)
    except (ValueError, OSError):
        log.warning("Unique icons unavailable")
        records = []
    for url, name, base in records:
        if base in sizes and name != "INCOMPLETE":
            rows.append((url, base, name, *sizes[base], "Unique"))
    return rows


def warm(rows):
    urls = list(dict.fromkeys(r[0] for r in rows))
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(icon, urls))


class Market:
    def __init__(self, league, trade, frame=None):
        self.frame = frame
        self.feed_lock = threading.Lock()
        self.league = league
        self.trade = trade
        self.exchange = {}
        self.rates = {}
        self.feeds = set()
        self.failed = set()
        self.prefix = hashlib.sha256(self.league.encode()).hexdigest()[:16]

        self.book = PriceBook(league)
        if self.book.stamp:
            self.rates = dict(self.book.rates)
            self.feeds.add("Currency")

    def rates_due(self):
        if self.book.changed():
            return True
        if self.book.stamp:
            return False
        try:
            return (
                time.time() - (CACHE / f"{self.prefix}-Currency.json").stat().st_mtime
                >= RATE_TTL
            )
        except OSError:
            return True

    def refresh_rates(self):
        if self.book.changed():
            book = PriceBook(self.league)
            if book.stamp:
                self.book = book
                self.rates = dict(book.rates)
                self.feeds = {"Currency"}
                self.failed.clear()
                self.exchange.clear()
                return
            if self.book.stamp:
                return
            self.book = book
        self.feeds.discard("Currency")
        self.failed.discard("Currency")
        self.feed("Currency")

    def feed(self, group):
        with self.feed_lock:
            if self.frame is not None and not self.frame.exists():
                raise TradeWait(time.time())
            self._feed(group)

    def _feed(self, group):
        if group in self.failed:
            raise ValueError("Feed unavailable")
        if group in self.feeds:
            return

        path = CACHE / f"{self.prefix}-{group}.json"
        # A market without a trade bridge is a strictly offline snapshot.
        local = self.trade is None or (group == "Currency" and not self.rates_due())
        try:
            if local:
                data = json.loads(path.read_text())
            else:
                data = get(NINJA, league=self.league, type=group).json()
            if not data.get("lines"):
                raise ValueError("Empty exchange feed")
            core = data["core"]
            units = {**core["rates"], core["primary"]: 1.0}
            ex = units["exalted"]
            if not positive(ex):
                raise ValueError("Missing exalted rate")
            names = {row["id"]: row["name"] for row in data["items"]}
            # Convert every category through the league's most recent currency
            # quote, even when a cached category still has an older core.
            factor = self.rates.get(core["primary"], ex) if group != "Currency" else ex
            values = {
                row["id"]: row["primaryValue"] * factor
                for row in data["lines"]
                if positive(row.get("primaryValue"))
            }
            # Core rates are units per primary currency. Prefer them to rounded lines.
            values.update({k: ex / v for k, v in units.items() if positive(v)})
            values["exalted"] = 1.0
            if group == "Currency":
                if not all(positive(values.get(k)) for k in ("divine", "chaos")):
                    raise ValueError("Incomplete currency rates")
                self.rates = values
            for ident in names.keys() & values.keys():
                self.exchange[names[ident].casefold()] = values[ident]
            if not local:
                save_json(path, data)
            self.feeds.add(group)
        except (ValueError, KeyError, OSError, TypeError):
            self.failed.add(group)
            raise

    def quote(self, base, name, group):
        price = self.book.lookup(base, name)
        if price is not None:
            source = "local_old" if time.time() - self.book.stamp > MAX_AGE else "local"
            return price, source, 0
        try:
            self.feed("Currency")
        except (KeyError, ValueError, OSError):
            self.rates.setdefault("exalted", 1.0)
        if not name and (
            group.startswith("Uncut")
            or group
            in (
                "StackableCurrency",
                "Omen",
                "MapFragment",
                "Breachstone",
                "SoulCore",
                "PinnacleKeyStackable",
                "AtlasCurrency",
                "IncubatorStackable",
            )
        ):
            preferred = {
                "SoulCore": ("Runes", "SoulCores", "Idols"),
                "Omen": ("Ritual",),
                "MapFragment": ("Fragments", "Ritual"),
                "PinnacleKeyStackable": ("Fragments",),
            }
            categories = (
                ("UncutGems",)
                if group.startswith("Uncut")
                else preferred.get(group, ())
            )
            for category in dict.fromkeys((*categories, *FEEDS)):
                if base.casefold() in self.exchange:
                    return self.exchange[base.casefold()], "exchange", 0
                try:
                    self.feed(category)
                except (ValueError, OSError, KeyError):
                    continue
            if base.casefold() in self.exchange:
                return self.exchange[base.casefold()], "exchange", 0
        if self.trade is None:
            listings = json.loads(quote_path(self.league, base, name).read_text())
        else:
            listings = self.trade.prices(self.league, base, name, frame=self.frame)
        if any(
            k in ("divine", "chaos", "exalted") and k not in self.rates
            for k, _ in listings
        ):
            raise RuntimeError("Currency conversion unavailable")
        values = [
            value * self.rates[k]
            for k, value in listings
            if k in self.rates and positive(value)
        ]
        if listings and not values:
            raise RuntimeError("No convertible listings")
        return (
            median(values) if values else None,
            "trade" if name else "base",
            len(values),
        )
