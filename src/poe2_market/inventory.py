"""Local scoring and manual feedback for PoE 2 inventory items."""
import argparse
import csv
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from . import inventory_market as market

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
CRAFTABLE = EQUIPMENT - {"waystones", "tablets", "precursor tablets", "charms",
                         "life flasks", "mana flasks", "relics"}


def rules():
    def read(name):
        path = CUSTOM / name
        return (path if path.exists() else ROOT / name).read_text(encoding="utf-8-sig")

    settings, table = read("inventory.json"), read("inventory-rules.csv")
    config = json.loads(settings)
    defaults = json.loads((ROOT / "inventory.json").read_text())
    for key in ("attack_targets", "caster_groups"):
        config[key] = {**defaults[key], **config.get(key, {})}
    for color in ("purple", "blue"):
        config["colors"].setdefault(color, defaults["colors"][color])
    for key in ("purple", "weapon_min_useful", "weapon_max_tier", "weapon_affixes",
                "craft_ilvl", "craft_affix", "craft_min_points", "craft_max_tier", "craft_max_weak",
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
    if not (1 <= config["craft_max_tier"] <= 10 and 0 <= config["craft_max_weak"] <= 4
            and config["craft_min_points"] > 0 and config["craft_affix"] > 0 and config["craft_ilvl"] > 0):
        raise ValueError("Invalid crafting thresholds")
    for color in ("gray", "red", "yellow", "green", "purple", "blue"):
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", config["colors"][color]):
            raise ValueError("Invalid frame color")
    if not entries or len({r[0] for r in entries}) != len(entries):
        raise ValueError("Missing or duplicate affix rules")
    bases = ROOT / "inventory-bases.json"
    base_rules = bases.read_text() if bases.exists() else "{}"
    version = hashlib.sha256(("gear-v4" + json.dumps(config, sort_keys=True) + table + base_rules).encode()).hexdigest()[:16]
    return config, entries, version


def clean(text):
    # Discard notes and anything that is not an item before writing to disk.
    text = text.replace("\r", "").strip()
    if len(text) > 16384 or not re.match(r"^Item Class: [^\n]+\nRarity: [^\n]+\n[^\n]+\n", text):
        raise ValueError("Expected English item text")
    return re.split(r"(?im)^Note:|^~(?:b/o|price) ", text)[0].rstrip()


def parse(text):
    text = clean(text)
    header = text.split("\n--------", 1)[0].rstrip().splitlines()
    level = re.search(r"(?m)^Item Level: (\d+)", text)
    item = dict(kind=header[0][12:].strip().lower().replace("-", " "), rarity=header[1][8:].strip(),
                name=header[2], base=header[-1], ilvl=int(level[1]) if level else 0,
                corrupted=bool(re.search(r"(?im)^(?:Corrupted|Mirrored|Sanctified)\s*$", text)),
                unidentified=bool(re.search(r"(?im)^Unidentified\s*$", text)), mods=[])
    if item["base"] in ("Uncut Skill Gem", "Uncut Spirit Gem", "Uncut Support Gem", "Thaumaturgic Flux"):
        level = re.search(r"(?m)^(?:Level|Tier): (\d+)\b", text)
        if level:
            item["exchange_level"] = int(level[1])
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


def affix_focus(kind, config):
    if kind in ("wands", "staves"):
        return set(config["caster_groups"][kind]) | {"mana", "infusions"}
    if kind in ATTACK:
        groups = config["weapon_affixes"]
        return set(groups["attack"]) | set(groups.get(kind, ()))
    return set(config["caster_groups"].get(kind, ()))


def complete_blocks(text, item):
    headers = re.findall(r"(?im)^\{[^}\n]*\b(?:Prefix|Suffix) Modifier\b", text)
    return len(item["mods"]) == len(headers)


def free_affixes(item):
    """Unused slots against the rare cap, including for magic bases."""
    limit = 2 if item["kind"] == "jewels" else 3
    prefixes = sum(m["side"] == "prefix" for m in item["mods"])
    suffixes = len(item["mods"]) - prefixes
    current = 1 if item["rarity"] == "Magic" else limit
    if item["kind"] not in CRAFTABLE or max(prefixes, suffixes) > current:
        return None, None
    return limit - prefixes, limit - suffixes


def craft_potential(item, text, config):
    mods = item["mods"]
    prefix, suffix = free_affixes(item)
    if (not (prefix or suffix) or item["corrupted"] or item["ilvl"] < config["craft_ilvl"]
            or not complete_blocks(text, item)):
        return None

    focus = affix_focus(item["kind"], config)
    weak, low_tier = [], []
    best = 0
    for mod in mods:
        key = mod["id"]
        # A poor roll of a weak stat still consumes just one slot.
        if mod["tier"] > config["craft_max_tier"]:
            low_tier.append(key)
        elif mod["points"] < config["craft_min_points"] or (focus and key not in focus):
            weak.append(key)
        elif mod["tier"] <= 2:
            best = max(best, mod["points"])

    allowed = config["craft_max_weak"] if len(mods) >= 3 else 0
    minimum = config["craft_affix"] if len(mods) == 1 else config["craft_min_points"]
    return dict(free_prefix=prefix, free_suffix=suffix, weak=weak, low_tier=low_tier,
                candidate=best >= minimum and len(weak) + len(low_tier) <= allowed)


def apply_craft_review(item):
    if item["color"] == "red" and item["craft_candidate"]:
        item.update(color="blue", divine_range=None)
        item["estimate"].update(review=True, review_reason="craft")


def appraisal(item, text, config, score, unknown, profile, use_market):
    kind, base = item["kind"], item["base"]
    caster = kind in ("wands", "staves")
    weapon = kind in ATTACK or caster
    focus = affix_focus(kind, config)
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


def evaluate(text, profile=None, *, use_market=True):
    """Score advanced clipboard text using local snapshots and/or the bundled rules."""
    if profile is None:
        profile = rules()
    config, entries, version = profile
    item = parse(text)
    for mod in item["mods"]:
        mod.update(id="unknown", label="Не оценено", points=0)
    if item["rarity"] not in ("Rare", "Magic"):
        estimate = (market.economy(item, config["league"]) if use_market else None) or {}
        color = market.COLORS[market.band(estimate["div"])] if estimate else "gray"
        return dict(**item, color=color, estimate=estimate, score=0, bonuses=[], adjustments=[],
                    divine_range=list(market.BANDS[color]) if estimate else None, craft_candidate=False,
                    version=version, league=config["league"], unknown=len(item["mods"]))
    resolve_base(item)
    base = base_catalog().get(item["base"], {})
    mods, kind = item["mods"], item["kind"]
    groups = {"*", kind}
    if kind in ATTACK:
        groups.add("attack")
    if kind in SHIELDS:
        groups.add("shields")
    supported = kind in EQUIPMENT and not item["unidentified"] and 0 < len(mods) <= 6
    for mod in mods:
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
    craft = craft_potential(item, text, config) if supported and not unknown else None
    if supported and unknown < len(mods):
        color, estimate = appraisal(item, text, config, score, unknown, base, use_market)
    else:
        color, estimate = "gray", {}
        if (supported and item["rarity"] == "Rare" and use_market
                and kind not in ATTACK | {"wands", "staves"}):
            # A novel modifier may already have close matches on the exact base.
            estimate = market.comparable(item, config["league"], {}, [0, 0, *defences(text)])
            if estimate.get("similarity", 0) >= .75 and "div" in estimate:
                color = market.COLORS[market.band(estimate["div"])]
    # The suggested band includes class-specific floors and ceilings. The raw
    # comparable price in estimate may fall outside this range.
    bounds = list(market.BANDS[color]) if color in market.BANDS else None
    item.update(divine_range=bounds, estimate=estimate, craft=craft, craft_candidate=bool(craft and craft["candidate"]),
                bonuses=bonuses, adjustments=adjustments, score=score, color=color, version=version,
                league=config["league"], unknown=unknown)
    apply_craft_review(item)
    return item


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


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("recent")
    sub.add_parser("replay")
    sub.add_parser("export")
    sub.add_parser("show").add_argument("id", type=int)
    feedback = sub.add_parser("label")
    feedback.add_argument("id", type=int)
    feedback.add_argument("color", choices=["gray", "red", "yellow", "green", "purple", "blue"])
    feedback.add_argument("--sold-ex", type=float)
    args = parser.parse_args()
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
