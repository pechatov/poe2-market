"""Local scoring and manual feedback for PoE 2 inventory items."""
import argparse
import csv
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import time

from PIL import Image, ImageDraw

import inventory_market as market

ROOT = Path(__file__).resolve().parent
STATE = Path(os.getenv("XDG_STATE_HOME", Path.home() / ".local/state")) / "exile-ui"
CUSTOM = Path(os.getenv("XDG_CONFIG_HOME", Path.home() / ".config")) / "exile-ui"
DATABASE = STATE / "inventory.sqlite3"
ATTACK = {"bows", "crossbows", "daggers", "spears", "claws", "flails", "quarterstaves",
          "talismans", "traps", "traptools", "one hand maces", "two hand maces", "one hand swords",
          "two hand swords", "one hand axes", "two hand axes"}
SHIELDS = {"shields", "tower shields", "crest shields", "targes"}
EQUIPMENT = ATTACK | SHIELDS | {"sceptres", "wands", "staves", "foci", "bucklers",
                               "rings", "amulets", "belts", "body armours", "helmets",
                               "boots", "gloves", "quivers", "jewels", "waystones", "tablets",
                               "precursor tablets", "charms", "life flasks", "mana flasks", "relics"}


# Panel-local grid edges measured at 3440 x 1440.
@dataclass(frozen=True)
class Grid:
    name: str
    offset: int
    x: tuple
    y: tuple

    @property
    def size(self):
        return self.x[-1] - self.x[0], self.y[-1] - self.y[0]

    def descriptor(self):
        return " ".join(map(str, (self.name, self.offset + self.x[0], self.y[0],
                                  *self.size, len(self.x)-1, len(self.y)-1)))


X = [20, 90, 160, 230, 301, 371, 441, 511, 582, 652, 722, 792, 863]
Y = [787, 857, 927, 997, 1068, 1138]
BAG = Grid("inventory", 2555, tuple(X), tuple(Y))
SHOP = Grid("shop", 0, tuple(range(22, 863, 70)), tuple(range(215, 1056, 70)))
KEY = (128, 0, 128)


def rules():
    def read(name):
        path = CUSTOM / name
        return (path if path.exists() else ROOT / name).read_text(encoding="utf-8-sig")

    settings, table = read("inventory.json"), read("inventory-rules.csv")
    config = json.loads(settings)
    defaults = json.loads((ROOT / "inventory.json").read_text())
    for key in ("attack_targets", "caster_groups"):
        config[key] = {**defaults[key], **config.get(key, {})}
    config["colors"].setdefault("purple", defaults["colors"]["purple"])
    for key in ("purple", "weapon_min_useful", "weapon_max_tier", "weapon_affixes",
                "sceptre_floors", "preferred_bases", "slot_combos"):
        config.setdefault(key, defaults[key])
    if set(config["attack_targets"]) != ATTACK or any(
            len(pair) != 2 or not all(isinstance(x, (int, float)) and x > 0 for x in pair)
            for pair in config["attack_targets"].values()):
        raise ValueError("Missing or invalid weapon DPS targets")
    if not 0 < config["yellow"] < config["green"] < config["purple"]:
        raise ValueError("Check inventory thresholds")
    entries = []
    for row in csv.DictReader(table.splitlines()):
        weights = [int(row[t]) for t in ("T1", "T2", "T3", "T4", "T5+")]
        entries.append((row["id"], row["classes"].split("|"),
                        re.compile(row["pattern"], re.I), weights, row["label"]))
    if not 1 <= config["weapon_min_useful"] <= 6 or not 1 <= config["weapon_max_tier"] <= 10:
        raise ValueError("Invalid weapon affix requirements")
    for color in ("gray", "red", "yellow", "green", "purple"):
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", config["colors"][color]):
            raise ValueError("Invalid frame color")
    if not entries or len({r[0] for r in entries}) != len(entries):
        raise ValueError("Missing or duplicate affix rules")
    bases = ROOT / "inventory-bases.json"
    base_rules = bases.read_text() if bases.exists() else "{}"
    version = hashlib.sha256(("gear-v3" + json.dumps(config, sort_keys=True) + table + base_rules).encode()).hexdigest()[:16]
    return config, entries, version


def clean(text):
    # Discard notes and anything that is not an item before writing to disk.
    text = text.replace("\r", "").strip()
    if len(text) > 16384 or not re.match(r"^Item Class: [^\n]+\nRarity: [^\n]+\n[^\n]+\n", text):
        raise ValueError("Expected English item text")
    return re.split(r"(?im)^Note:|^~(?:b/o|price) ", text)[0].rstrip()


def parse(text):
    text = clean(text)
    header = text.split("\n--------", 1)[0].splitlines()
    level = re.search(r"(?m)^Item Level: (\d+)", text)
    item = dict(kind=header[0][12:].strip().lower().replace("-", " "), rarity=header[1][8:].strip(),
                name=header[2], base=header[-1], ilvl=int(level[1]) if level else 0,
                corrupted=bool(re.search(r"(?im)^(?:Corrupted|Mirrored|Sanctified)\s*$", text)),
                unidentified=bool(re.search(r"(?im)^Unidentified\s*$", text)), mods=[])
    stack = re.search(r"(?m)^Stack Size: ([\d,]+)\s*/", text)
    item["quantity"] = int(stack[1].replace(",", "")) if stack else 1
    for match in re.finditer(r"(?m)^\{ *([^}\n]+)\}\s*\n((?:(?!\{|--------)[^\n]+(?:\n|$))+)", text):
        desc, body = match.groups()
        side = re.search(r"\b(Prefix|Suffix)\b", desc, re.I)
        if not side:
            continue
        tier = re.search(r"\bTier:\s*(\d+)", desc, re.I)
        item["mods"].append(dict(side=side[1].lower(), tier=int(tier[1]) if tier else None,
                                 fractured="fractured" in desc.lower(), text=body.strip(),
                                 modifier=desc.strip()))
    return item


def weapon_dps(text):
    """Read final weapon properties, before sockets, skill text and affixes."""
    sections = clean(text).split("\n--------\n")
    if len(sections) < 2:
        return None
    stats = sections[1]
    speed = re.search(r"(?m)^Attacks per Second: (\d+(?:\.\d+)?)", stats)
    if not speed or float(speed[1]) <= 0:
        return None
    aps = float(speed[1])
    damage = {}
    for kind, values in re.findall(r"(?m)^(Physical|Elemental|Fire|Cold|Lightning|Chaos) Damage: (.+)$", stats):
        ranges = re.findall(r"(\d+)\s*[-–]\s*(\d+)", values)
        if not ranges or any(int(low) > int(high) for low, high in ranges):
            return None
        damage[kind] = sum((int(low) + int(high)) / 2 for low, high in ranges) * aps
    if not damage or not any(damage.values()):
        return None
    phys = damage.get("Physical", 0)
    ele = damage.get("Elemental", sum(damage.get(e, 0) for e in ("Fire", "Cold", "Lightning")))
    chaos = damage.get("Chaos", 0)
    return dict(aps=aps, physical=round(phys, 2), elemental=round(ele, 2),
                chaos=round(chaos, 2), total=round(phys + ele + chaos, 2))


def weapon_score(item, text, config, strong, score, changes):
    kind = item["kind"]
    mods = {m["id"] for m in item["mods"] if m["points"] > 0}
    if kind in config["caster_groups"]:
        # A caster's weapon damage does not describe spells or minions.
        core = set(config["caster_groups"][kind])
        if len(strong & core) >= 3:
            changes.append(("caster_synergy", 10))
        elif not mods & core and len(item["mods"]) >= 4:
            changes.append(("missing_caster_stats", min(-15, config["yellow"] - 1 - score)))
        return
    if kind not in ATTACK:
        return
    dps = weapon_dps(text)
    if not dps:
        return
    item["dps"] = dps
    physical, total = config["attack_targets"][kind]
    ratio = max(dps["physical"] / physical, dps["total"] / total)
    item["dps_ratio"] = round(ratio, 3)
    utility = strong & {"skill_level", "arrows", "grenade", "shade", "traps", "minion_level"}
    if ratio >= 1:
        changes.append(("high_weapon_dps", max(12, config["green"] - score)))
    elif ratio >= 0.80:
        changes.append(("good_weapon_dps", max(6, config["yellow"] - score)))
    elif ratio < 0.60 and not utility:
        changes.append(("low_weapon_dps", min(-18, config["yellow"] - 1 - score)))
    elif ratio < 0.80 and not utility and score >= config["green"]:
        changes.append(("moderate_weapon_dps", config["green"] - 1 - score))
    # A conversion build can still use high physical DPS. Only penalise
    # unsupported elemental scaling on a weak weapon without a utility roll.
    elemental_attacks = any("elemental damage with attacks" in m["text"].lower() for m in item["mods"])
    if (elemental_attacks and not utility and ratio < 0.70 and
            dps["elemental"] < 0.20 * dps["total"] and mods & {"phys", "flat_phys"}):
        changes.append(("weak_elemental_scaling", -10))


@lru_cache(maxsize=1)
def base_catalog():
    return json.loads((ROOT / "inventory-bases.json").read_text())


def resolve_base(item):
    base = item["base"]
    if base in base_catalog() or item["rarity"] != "Magic":
        return
    # A magic item usually has only one name line, including its affixes.
    name = " " + base + " "
    matches = [b for b, profile in base_catalog().items()
               if profile["kind"] == item["kind"] and " " + b + " " in name]
    if matches:
        item["base"] = max(matches, key=len)


def defences(text):
    block = text.replace("\r", "").split("\n--------\n")
    values = {}
    if len(block) > 1:
        for key, val in re.findall(r"(?m)^(Energy Shield|Armour|Evasion Rating): ([\d,]+)", block[1]):
            values[key] = int(val.replace(",", ""))
    return [values.get(k, 0) for k in ("Energy Shield", "Armour", "Evasion Rating")]


def appraisal(item, text, config, score, unknown, profile, use_market):
    kind, base = item["kind"], item["base"]
    caster = kind in ("wands", "staves")
    weapon = kind in ATTACK or caster
    if caster:
        focus = set(config["caster_groups"][kind]) | {"mana", "infusions"}
    elif weapon:
        groups = config["weapon_affixes"]
        focus = set(groups["attack"]) | set(groups.get(kind, ()))
    else:
        focus = set(config["caster_groups"].get(kind, ()))
    preferred = set(profile.get("preferred", []))
    if "energy_shield" in profile.get("defence", ()):
        preferred.update(("es", "es_pct"))
    if {"armour", "evasion"}.intersection(profile.get("defence", ())):
        preferred.update(("def_pct", "def_flat"))

    priority, useful = {}, []
    for mod in item["mods"]:
        key = mod["id"]
        if mod["points"] <= 0:
            continue
        if (not weapon or key in focus) and mod["tier"] <= config["weapon_max_tier"]:
            useful.append(key)
        weight = 1 + (key in preferred) + (key in focus)
        if key in ("spell_level", "skill_level", "arrows", "movement", "shade"):
            weight += 2
        if kind == "sceptres" and key in ("spirit", "minion_level"):
            weight = 9
        for label in market.signature([(mod["tier"], mod["text"])]):
            priority[label] = weight

    fallback = sum(score >= config[name] for name in ("yellow", "green", "purple"))
    info = {"source": "rules", "useful": useful, "build_samples": profile.get("samples", 0)}
    ceiling, floor = 3, 0
    if kind == "sceptres":
        levels, spirit = market.sceptre_stats(market.signature((m["tier"], m["text"]) for m in item["mods"]))
        floors = config["sceptre_floors"]
        floor = max((market.band(div) for lvl, pct, div in floors.get(base, floors["default"])
                     if levels >= lvl and spirit >= pct), default=0)
        info.update(minion_levels=levels, spirit_pct=spirit, floor=market.COLORS[floor])
        # Two strong aura rolls can serve support builds even without minion levels.
        aura = sum(k in ("aura", "ally_speed", "ally_damage", "ally_crit", "puppet") for k in useful)
        if not floor and aura < 2:
            ceiling = 1 if aura and (levels >= 3 or spirit >= 45) else 0
        if not floor and aura >= 2:
            fallback = min(fallback, 2)
    elif weapon:
        if len(useful) < config["weapon_min_useful"]:
            ceiling = 0
            info["reason"] = "weapon_affixes"
        elif caster and not set(useful).intersection(("spell_level", "spell_damage", "extra")):
            ceiling = 0
            info["reason"] = "missing_spell_scaling"
        elif item.get("dps_ratio", 1) < .6 and not set(useful).intersection(
                ("skill_level", "arrows", "shade", "grenade", "traps")):
            ceiling = 0
            info["reason"] = "low_dps"
    elif len(useful) < 2 or score < config["yellow"]:
        ceiling = 0
    elif len(useful) < 3:
        ceiling = 1
    elif len(useful) < 4:
        ceiling = 2

    if use_market and ceiling:
        dps = item.get("dps", {})
        stats = [dps.get("total", 0), dps.get("physical", 0), *defences(text)]
        info.update(market.comparable(item, config["league"], priority, stats))

    if info.get("similarity", 0) >= .75 and ceiling:
        ceiling = 3
    value = market.band(info["div"]) if "div" in info else fallback
    if "div" in info and not floor and info["similarity"] < .65:
        value = min(value, fallback + 1)
    choice = max(floor, min(value, ceiling))
    if choice != value:
        info["constraint"] = "floor" if choice > value else "ceiling"
    if not choice and unknown:
        return "gray", info
    return market.COLORS[choice], info


def evaluate(text, profile, *, use_market=True):
    config, entries, version = profile
    item = parse(text)
    resolve_base(item)
    base = base_catalog().get(item["base"], {})
    mods, kind = item["mods"], item["kind"]
    groups = {"*", kind}
    if kind in ATTACK:
        groups.add("attack")
    if kind in SHIELDS:
        groups.add("shields")
    supported = (kind in EQUIPMENT and item["rarity"] in ("Rare", "Magic") and
                 not item["unidentified"] and 0 < len(mods) <= 6)
    for mod in mods:
        mod.update(id="unknown", label="Не оценено", points=0)
        tier = mod["tier"]
        if not supported or not tier:
            continue
        # Hybrid lines belong to a single affix. The first applicable rule wins.
        for key, classes, pattern, weights, label in entries:
            if groups.isdisjoint(classes):
                continue
            if any(pattern.search(line) for line in mod["text"].splitlines()):
                mod.update(id=key, label=label, points=weights[min(tier, 5)-1])
                break

    bonuses = []
    top = [m["id"] for m in mods if m["points"] > 0 and m["tier"] <= 2]
    strong = set(top)
    combos = list(config["combos"])
    combos.extend((left, right, points) for kinds, left, right, points in config["slot_combos"]
                  if kind in kinds.split("|"))
    for left, right, points in combos:
        pair = next(((a, b) for j, a in enumerate(top) if a in left.split("|")
                     for k, b in enumerate(top) if j != k and b in right.split("|")), None)
        if pair:
            bonuses.append([*pair, points])
    score = sum(m["points"] for m in mods) + sum(row[2] for row in bonuses)
    adjustments = []
    if supported:
        if len(strong) >= 2 and item["base"] in config["preferred_bases"]:
            adjustments.append(("base", 4))
        popular = strong.intersection(base.get("preferred", []))
        if len(popular) >= 2:
            adjustments.append(("build_affixes", min(6, 2 * len(popular))))
        defence = base.get("defence", [])
        if defence and len(strong) >= 2:
            matching = (("energy_shield" in defence and {"es", "es_pct"} <= strong)
                        or (("armour" in defence or "evasion" in defence) and {"def_flat", "def_pct"} <= strong))
            if matching:
                adjustments.append(("base_defences", 6 if base["level"] >= 60 else 2))
            if base["level"] < 40 and strong.intersection(("es_pct", "def_pct")):
                adjustments.append(("low_base_defence", -10))
        if kind not in ATTACK and len(strong) >= 3:
            adjustments.append(("multiple_top_affixes", 8))
        weapon_score(item, text, config, strong, score + sum(n for _, n in adjustments), adjustments)
    score += sum(delta for reason, delta in adjustments)
    unknown = sum(m["id"] == "unknown" for m in mods)
    craft = (not item["corrupted"] and (len(mods) <= 4 or any(m["fractured"] for m in mods))
             and item["ilvl"] >= config["craft_ilvl"]
             and any(m["points"] >= config["craft_affix"] and m["tier"] <= 2 for m in mods))
    if supported and unknown < len(mods):
        color, estimate = appraisal(item, text, config, score, unknown, base, use_market)
    else:
        estimate = (market.economy(item, config["league"]) if use_market else None) or {}
        color = market.COLORS[market.band(estimate["div"])] if estimate else "gray"
        if (not estimate and supported and item["rarity"] == "Rare" and use_market
                and kind not in ATTACK | {"wands", "staves"}):
            # A novel modifier may already have close matches on the exact base.
            estimate = market.comparable(item, config["league"], {}, [0, 0, *defences(text)])
            if estimate.get("similarity", 0) >= .75 and "div" in estimate:
                color = market.COLORS[market.band(estimate["div"])]
    item.update(estimate=estimate, craft_candidate=craft and not unknown and supported)
    return dict(**item, bonuses=bonuses, adjustments=adjustments, score=score, color=color, version=version,
                league=config["league"], unknown=unknown)


def history(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS evaluations(
            id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, league TEXT NOT NULL,
            version TEXT NOT NULL, kind TEXT, base TEXT, ilvl INTEGER, score INTEGER,
            color TEXT, position TEXT, details TEXT NOT NULL, item_text TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS feedback(
            id INTEGER PRIMARY KEY, evaluation_id INTEGER NOT NULL REFERENCES evaluations(id),
            ts INTEGER NOT NULL, label TEXT NOT NULL, sold_ex REAL);
    """)
    return db


def record(db, text, result, pos):
    with db:
        return db.execute("INSERT INTO evaluations VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?)",
                          (int(time.time()), result["league"], result["version"], result["kind"],
                           result["base"], result["ilvl"], result["score"], result["color"],
                           json.dumps(pos), json.dumps(result, ensure_ascii=False), clean(text))).lastrowid


def label(db, ident, color, sold_ex=None):
    if not db.execute("SELECT 1 FROM evaluations WHERE id=?", (ident,)).fetchone():
        raise ValueError("No such evaluation")
    if sold_ex is not None and not 0 < sold_ex < float("inf"):
        raise ValueError("Enter the actual sale price in exalted orbs")
    with db:
        db.execute("INSERT INTO feedback VALUES(NULL,?,?,?,?)", (ident, int(time.time()), color, sold_ex))


def inventory_visible(image):
    # Test distinct dark letters, gilded header and tabs, all from the same frame.
    if image.size != (885, 1140):
        return False
    gold = [(355,88), (438,96), (462,96), (471,95), (522,90), (377,98), (394,101), (520,95)]
    dark = [(363,92), (415,102), (489,96)]
    return (sum(min(image.getpixel(p)[:2]) >= 190 for p in gold) >= 6
            and sum(max(image.getpixel(p)[:3]) < 65 for p in dark) >= 2)


def shop_visible(image):
    """Match Merchant lettering and the active Shop tab, excluding Earnings."""
    if image.size != (885, 1140):
        return False
    gold = [(333,91), (356,96), (408,91), (438,89), (457,96), (492,96), (534,94), (553,94)]
    ink = [(366,96), (385,99), (397,95), (450,95), (499,96), (505,97)]
    shop_tab = [(257,139), (265,157), (324,139), (330,153)]
    earnings_tab = [(360,133), (385,158), (415,135), (511,136)]
    return (sum(min(image.getpixel(p)[:2]) > 190 for p in gold) >= 6
            and sum(max(image.getpixel(p)[:3]) < 65 for p in ink) >= 5
            and sum(55 < image.getpixel(p)[0] < 145 for p in shop_tab) >= 3
            and sum(image.getpixel(p)[0] > 155 for p in earnings_tab) >= 3)


def panels(shot):
    # Wine sends the two edges of one capture, omitting the middle of the screen.
    if shot.size != (1770, 1140):
        return {}
    images = {}
    for grid, x, check in ((SHOP, 0, shop_visible), (BAG, 885, inventory_visible)):
        panel = shot.crop((x, 0, x + 885, 1140))
        if check(panel):
            images[grid.name] = (grid, panel, {})
    return images


@lru_cache(maxsize=1)
def sizes():
    path = Path(os.getenv("XDG_CACHE_HOME", Path.home() / ".cache")) / "exile-ui/favours/base_items.json"
    try:
        return {v["name"].lower(): (v["inventory_width"], v["inventory_height"])
                for v in json.loads(path.read_text()).values()
                if v.get("release_state") == "released" and v.get("name")
                and 1 <= v["inventory_width"] <= 2 and 1 <= v["inventory_height"] <= 4}
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return {}


def dimensions(result):
    kind = result["kind"]
    # Even items without scoring rules can occupy multiple cells.
    size = sizes().get(result["base"].lower())
    if size:
        return size
    if kind not in EQUIPMENT or kind in {"rings", "amulets"}:
        return 1, 1
    if kind in {"gloves", "boots", "helmets", "bucklers", "claws", "talismans", "traps", "traptools"}:
        return 2, 2
    if kind in {"crossbows", "bows", "quarterstaves", "tower shields"} or kind.startswith("two hand"):
        return 2, 4
    if kind in {"spears", "staves"}:
        return 1, 4
    if kind in {"wands", "daggers"}:
        return 1, 3
    if kind == "belts":
        return 2, 1
    return 2, 3


def overlaps(first, second):
    x, y, w, h = first
    a, b, width, height = second
    return x < a + width and a < x + w and y < b + height and b < y + h


def footprint(image, col, row, size, grid=BAG, occupied=()):
    """Prefer free cells and avoid crossing intact grid lines."""
    w, h = size
    cols, rows = len(grid.x)-1, len(grid.y)-1
    if not (0 <= col < cols and 0 <= row < rows and 1 <= w <= 2 and 1 <= h <= 4):
        raise ValueError("Invalid inventory cell")
    pixels = image.load()

    @lru_cache(None)
    def seam(vertical, index, segment):
        edges, spans = (grid.x, grid.y) if vertical else (grid.y, grid.x)
        if index in (0, len(edges)-1):
            return 20

        def intensity(p, q):
            # Green retains contrast against the red background of unusable gear.
            channel = 1 if grid == SHOP else 0
            return pixels[p, q][channel] if vertical else pixels[q, p][channel]

        def contrast(p):
            return sum(intensity(p, q) > max(intensity(p-2, q), intensity(p+2, q)) + 21
                       for q in range(spans[segment]+6, spans[segment+1]-5, 3))
        return max(contrast(edges[index]+d) for d in (-1, 0, 1))

    def score(pos):
        x, y = pos
        vertical = sum(seam(True, i, j) * (1 if i in (x, x+w) else -1)
                       for i in range(x, x+w+1) for j in range(y, y+h))
        horizontal = sum(seam(False, j, i) * (1 if j in (y, y+h) else -1)
                         for i in range(x, x+w) for j in range(y, y+h+1))
        # A thin diagonal weapon may leave most of an inner seam visible.
        # A full line across the entire rectangle usually separates two items.
        intact = 18  # At least 18 of the 20 sampled pixels per cell edge.
        dividers = sum(all(seam(True, i, j) >= intact for j in range(y, y+h))
                       for i in range(x+1, x+w))
        dividers += sum(all(seam(False, j, i) >= intact for i in range(x, x+w))
                        for j in range(y+1, y+h))
        rect = (x, y, w, h)
        free = all(other == rect or not overlaps(rect, other) for other in occupied)
        return free, -dividers, vertical + horizontal

    candidates = [(x, y) for x in range(max(0, col-w+1), min(col, cols-w)+1)
                  for y in range(max(0, row-h+1), min(row, rows-h)+1)]
    left, top = max(candidates, key=score)
    return left, top, w, h


def mark_frame(frames, pos, color):
    # If every possible placement conflicted, discard only the stale marks.
    for other in list(frames):
        if other != pos and overlaps(pos, other):
            del frames[other]
    frames[pos] = color


def render(frames, colors, grid=BAG):
    canvas = Image.new("RGB", grid.size, KEY)
    draw = ImageDraw.Draw(canvas)
    for (x, y, w, h), color in frames.items():
        area = (grid.x[x]-grid.x[0]+1, grid.y[y]-grid.y[0]+1,
                grid.x[x+w]-grid.x[0]-2, grid.y[y+h]-grid.y[0]-2)
        draw.rectangle(area, outline="#120f14", width=5)
        draw.rectangle((area[0]+1, area[1]+1, area[2]-1, area[3]-1), outline=colors[color], width=3)
    return canvas


def refresh_shop(views, image):
    """Replace the shop grid and its marks without touching the backpack."""
    if "shop" not in views or image.size != (885, 1140):
        raise ValueError("Unexpected shop tab")
    views["shop"] = (SHOP, image, {})


def serve(spool):
    folder = spool / "inventory"
    folder.mkdir(exist_ok=True)
    db = history(DATABASE)
    active, views, shop_tab = None, {}, 0
    profile = rules()
    while spool.is_dir():
        for job in sorted(folder.glob("*.job"), key=lambda p: p.stat().st_mtime_ns):
            try:
                session, action = job.stem.split("_", 1)
                if action == "open":
                    active, views, shop_tab = None, {}, 0
                    with Image.open(job) as src:
                        shot = src.convert("RGB")
                    views = panels(shot)
                    del shot
                    logging.info("Detected panels: %s", ", ".join(views) or "none")
                    if views:
                        profile = rules()
                        active = session
                        ready = "\n".join(grid.descriptor() for grid, _, _ in views.values())
                        job.with_suffix(".tmp").write_text(ready, encoding="ascii")
                        job.with_suffix(".tmp").replace(job.with_suffix(".ready"))
                elif action == "close":
                    if active == session:
                        active, views = None, {}
                elif session == active and action.startswith("tab"):
                    tab = int(action[3:])
                    if tab > shop_tab:
                        with Image.open(job) as src:
                            refresh_shop(views, src.convert("RGB"))
                        shop_tab = tab
                        logging.info("Refreshed shop tab %s", tab)
                elif session == active:
                    coords, text = job.read_text(encoding="utf-8-sig").split("\n", 1)
                    name, col, row, tab = coords.split()
                    if name == "shop" and int(tab) != shop_tab:
                        continue
                    grid, image, frames = views[name]
                    result = evaluate(text, profile)
                    result["panel"] = name
                    pos = footprint(image, int(col), int(row), dimensions(result), grid, frames)
                    ident = record(db, text, result, pos)
                    logging.info("Evaluation #%s in %s: %s %s at %s", ident, name, result["color"], result["score"], pos)
                    mark_frame(frames, pos, result["color"])
                    render(frames, profile[0]["colors"], grid).save(job.with_suffix(".tmp"), format="BMP")
                    job.with_suffix(".tmp").replace(job.with_suffix(".bmp"))
            except Exception:
                logging.exception("Inventory request failed")
            finally:
                job.unlink(missing_ok=True)
        time.sleep(0.025)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve").add_argument("spool", type=Path)
    sub.add_parser("recent")
    sub.add_parser("replay")
    sub.add_parser("export")
    sub.add_parser("show").add_argument("id", type=int)
    feedback = sub.add_parser("label")
    feedback.add_argument("id", type=int)
    feedback.add_argument("color", choices=["gray", "red", "yellow", "green", "purple"])
    feedback.add_argument("--sold-ex", type=float)
    args = parser.parse_args()
    if args.command == "serve":
        logging.basicConfig(level=logging.INFO, format="%(asctime)s Inventory %(message)s")
        return serve(args.spool)
    db = history(DATABASE)
    if args.command == "label":
        label(db, args.id, args.color, args.sold_ex)
    elif args.command == "show":
        row = db.execute("SELECT details FROM evaluations WHERE id=?", (args.id,)).fetchone()
        if not row:
            parser.error("Unknown evaluation")
        print(json.dumps(json.loads(row[0]), indent=2, ensure_ascii=False))
    elif args.command == "recent":
        for row in db.execute("SELECT id, datetime(ts,'unixepoch','localtime'), "
                              "coalesce(json_extract(details, '$.panel'), 'inventory'), base, score, color "
                              "FROM evaluations ORDER BY id DESC LIMIT 25"):
            print(*row, sep="  ")
    elif args.command == "export":
        for ident, stamp, details, text, color, sold_ex in db.execute(
                "SELECT e.id, e.ts, e.details, e.item_text, f.label, f.sold_ex FROM evaluations e "
                "LEFT JOIN feedback f ON f.id=(SELECT max(id) FROM feedback WHERE evaluation_id=e.id)"):
            print(json.dumps(dict(id=ident, ts=stamp, result=json.loads(details), item=text,
                                  label=color, sold_ex=sold_ex), ensure_ascii=False))
    else:
        profile = rules()
        total = before = after = 0
        for ident, text, color, expected in db.execute(
                "SELECT e.id, e.item_text, e.color, f.label FROM evaluations e LEFT JOIN feedback f "
                "ON f.id=(SELECT max(id) FROM feedback WHERE evaluation_id=e.id)"):
            new = evaluate(text, profile)
            if expected:
                total += 1
                before += color == expected
                after += new["color"] == expected
            if color != new["color"] or expected:
                print(ident, new["base"], color, "->", new["color"], new["score"], "label", expected)
        print(f"Label matches: {before}/{total} recorded, {after}/{total} with current rules")


if __name__ == "__main__":
    main()
