"""Offline analysis of the PoB Redux corpus (CC BY 4.0, https://github.com/pobredux/corpus-public)."""
import argparse
import collections
import csv
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from poe2_market import inventory as inv

CLASSES = {"Gloves": "gloves", "Boots": "boots", "Warstaff": "quarterstaves", "TrapTool": "traps", "Focus": "foci", "Staff": "staves",
           "CrestShield": "crest shields", "TowerShield": "tower shields", "Body Armour": "body armours"}
SLOTS = {"Helmet", "Gloves", "Boots", "Ring 1", "Ring 2", "Ring 3", "Amulet", "Belt", "Body Armour"}
MOD = re.compile(r'^\s*\["([^"]+)"\] = \{ type = "(Prefix|Suffix)", affix = ".*?", (.+?), statOrder = .*?'
                 r'level = (\d+), group = "([^"]+)", weightKey = \{(.*?)\}, weightVal = \{(.*?)\}')


def catalog(path):
    # Parse the data as text. Never execute a Lua file.
    mods, families = {}, collections.defaultdict(list)
    for line in path.read_text().splitlines():
        m = MOD.match(line)
        if not m:
            continue
        key, side, desc, level, group, keys, weights = m.groups()
        family = (side, group, re.sub(r'\d+_*$', '', key))
        tags = list(zip(re.findall(r'"([^"]+)"', keys), map(int, re.findall(r'\d+', weights))))
        families[family].append((int(level), tags))
        mods[key] = (family, int(level), tags, re.findall(r'"([^"]+)"', desc))
    return mods, families, range_index(mods)


NUMBER = re.compile(r"\d+(?:\.\d+)?")
INTERVAL = re.compile(r"\((\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)\)")


def range_index(mods):
    index = collections.defaultdict(list)
    for key, (_, _, _, lines) in mods.items():
        if len(lines) != 1:
            continue
        bounds = []
        def collect(match):
            lo, hi = match.groups()
            bounds.append((float(lo), float(hi)))
            return "#"
        pattern = INTERVAL.sub(collect, lines[0].lower())
        if bounds:
            index[pattern].append((key, bounds))
    return index


def infer_mods(raw, base, data):
    # Older PoB exports have no mod IDs. Keep only unambiguous single-stat rolls.
    m = re.search(r"(?m)^Implicits: (\d+)\n", raw)
    if not m:
        return
    for line in raw[m.end():].splitlines()[int(m[1]):]:
        if re.search(r"\{(?:crafted|desecrated|enchant|rune|custom)\}", line):
            continue
        line = re.sub(r"\{[^}]+\}", "", line.lower())
        values = list(map(float, NUMBER.findall(line)))
        matches = []
        for key, bounds in data[2].get(NUMBER.sub("#", line), []):
            if len(bounds) == len(values) and all(lo <= x <= hi for x, (lo, hi) in zip(values, bounds)):
                if tier_for(key, base, data):
                    matches.append(key)
        if len(matches) == 1:
            key = matches[0]
            yield data[0][key][0][0], key


def tier_for(key, base, catalog):
    mods, families, _ = catalog
    if key not in mods or base is None:
        return None
    family, level, tags, lines = mods[key]

    def eligible(weights):
        return next((w for tag, w in weights if tag in base['tags']), 0)

    if not eligible(tags):
        return None
    return 1 + len({lvl for lvl, weights in families[family] if lvl > level and eligible(weights)})


def equipment(path):
    items = ET.parse(path).find("Items")
    chosen = items.find(f"ItemSet[@id='{items.get('activeItemSet', '1')}']")
    if chosen is None:
        raise ValueError("No active item set")
    suffix = {"1": "", "2": " Swap", "3": " Set 3"}[items.get("weaponSet", "1")]
    slots = SLOTS | {"Weapon 1" + suffix, "Weapon 2" + suffix}
    texts = {item.get("id"): item.text.strip() for item in items.findall("Item")}
    for node in chosen.findall("Slot"):
        slot = node.get("name")
        if slot in slots and node.get("itemId") in texts:
            yield slot.split(" Swap")[0].split(" Set")[0], texts[node.get("itemId")]


def estimated_properties(raw, info):
    """Approximate local weapon stats from PoB rolls for the offline comparison only."""
    stats = info["properties"]
    if not stats.get("attack_time"):
        return []
    damage = collections.defaultdict(lambda: [0, 0])
    damage["Physical"] = [stats["physical_damage_min"] or 0, stats["physical_damage_max"] or 0]
    phys = speed = 0
    quality = re.search(r"(?m)^Quality: (\d+)", raw)
    for line in raw.splitlines():
        if line.startswith(("Prefix:", "Suffix:")):
            continue
        roll = re.search(r"\{range:([\d.]+)\}", line)
        text = re.sub(r"\{[^{}]*\}", "", line)
        if roll:
            def interpolate(m):
                lo, hi = map(int, m.groups())
                return str(round(lo + (hi-lo)*float(roll[1])))
            text = re.sub(r"\((\d+)-(\d+)\)", interpolate, text)
        flat = re.fullmatch(r"Adds (\d+) to (\d+) (Physical|Fire|Cold|Lightning|Chaos) Damage", text, re.I)
        if flat:
            pair = damage[flat[3].title()]
            pair[0] += int(flat[1])
            pair[1] += int(flat[2])
        if m := re.fullmatch(r"(\d+)% increased Physical Damage", text, re.I):
            phys += int(m[1])
        if m := re.fullmatch(r"(\d+)% increased Attack Speed", text, re.I):
            speed += int(m[1])
    scale = (1 + phys/100) * (1 + (int(quality[1]) if quality else 0)/100)
    damage["Physical"] = [round(n * scale) for n in damage["Physical"]]
    aps = 1000 / stats["attack_time"] * (1 + speed/100)
    return [f"{k} Damage: {lo}-{hi}" for k, (lo, hi) in damage.items()] + [f"Attacks per Second: {aps:.2f}"]


def parse_item(raw, bases, catalog):
    lines = raw.splitlines()
    rarity = lines[0].split(": ")[1].title()
    name = lines[1]
    base = lines[2] if rarity in ("Rare", "Unique", "Relic") else name
    if rarity == "Normal":
        base = re.sub(r"^(?:Exceptional |Superior |Runeforged )+", "", base)
    info = bases.get(base)
    kind = info["item_class"] if info else ""
    kind = CLASSES.get(kind, kind.lower() + "s") if kind else ""
    result = dict(base=base, kind=kind, rarity=rarity, name=name, mods=[], unknown_ids=[])
    if rarity != "Rare" or kind not in inv.EQUIPMENT:
        return result
    ilvl = re.search(r"(?m)^Item Level: (\d+)", raw)
    parts = [f"Item Class: {kind.title()}", "Rarity: Rare", name, base, "--------",
             "Item Level: " + (ilvl[1] if ilvl else "0"), "--------"]
    if kind in inv.ATTACK:
        parts[4:4] = ["--------", *estimated_properties(raw, info)]
    ids = re.findall(r"(?m)^(Prefix|Suffix): (?:\{.*?\})*(\w+)$", raw)
    result["source"] = "id" if ids else "range"
    for side, key in ids or infer_mods(raw, info, catalog):
        if key == "None":
            continue
        tier = tier_for(key, info, catalog)
        if tier is None:
            result["unknown_ids"].append(key)
            continue
        lines = catalog[0][key][-1]
        result["mods"].append((key, tier, lines))
        parts.append('{ ' + side + ' Modifier "' + key + '" (Tier: ' + str(tier) + ') }')
        parts.extend(lines)
    if "Corrupted" in raw or "Sanctified" in raw or "Mirrored" in raw:
        parts.extend(["--------", "Corrupted"])
    result["text"] = "\n".join(parts)
    return result


def sample(snapshot, bases_file, mods_file, league_type="SC"):
    bases = {b['name']: b for b in json.loads(bases_file.read_text()).values()
             if b.get('release_state') == 'released' and b.get('name')}
    mods = catalog(mods_file)
    profiles = json.loads((snapshot / "index.json").read_text())["builds"]
    seen = collections.Counter()
    for profile in sorted(profiles, key=lambda p: p["id"]):
        asc = profile["ascendancy"]
        if asc == "None" or profile["leagueType"] != league_type or profile["gear"] != "full" or profile["duplicateOf"]:
            continue
        seen[asc] += 1
        cohort = "check" if seen[asc] % 4 == 0 else "fit"
        gear = []
        for slot, raw in equipment(snapshot / "builds" / (profile["id"] + ".xml")):
            item = parse_item(raw, bases, mods)
            gear.append(dict(slot=slot, **item))
        yield dict(asc=asc, number=seen[asc], cohort=cohort, level=profile["level"], gear=gear)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("bases", type=Path)
    parser.add_argument("mods", type=Path)
    parser.add_argument("--league-type", choices=("SC", "HC", "SSF"), default="SC")
    parser.add_argument("--affixes", type=Path, help="Write frequency table by equipment type and tier")
    args = parser.parse_args()
    counts = collections.defaultdict(collections.Counter)
    totals = collections.Counter()
    inv.CUSTOM = inv.ROOT  # Benchmark the shipped rules regardless of local overrides.
    profile = inv.rules()
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("ascendancy", "number", "split", "level", "slot", "rarity", "name", "base", "kind",
                     "source", "affixes", "unranked", "estimated_dps", "score", "color"))
    for char in sample(args.snapshot, args.bases, args.mods, args.league_type):
        for item in char["gear"]:
            score = inv.evaluate(item["text"], profile, use_market=False) if item.get("mods") else {}
            if item["rarity"] == "Rare":
                totals[item["kind"]] += 1
                seen = set()
                for mod in score.get("mods", []):
                    key = (item["kind"], mod["id"], mod["label"])
                    counts[key][min(mod["tier"], 5)] += 1
                    seen.add(key)
                for key in seen:
                    counts[key]["items"] += 1
            writer.writerow((char["asc"], char["number"], char["cohort"], char["level"], item["slot"],
                             item["rarity"], item["name"], item["base"], item["kind"], item.get("source"),
                             "|".join(f"{k}:T{t}" for k, t, _ in item["mods"]),
                             "|".join(item["unknown_ids"]), score.get("dps", {}).get("total"),
                             score.get("score"), score.get("color", "gray" if item["rarity"] == "Rare" else "")))


    if args.affixes:
        with args.affixes.open("w", encoding="utf-8", newline="") as output:
            table = csv.writer(output, lineterminator="\n")
            table.writerow(("kind", "id", "label", "items", "out_of", "T1", "T2", "T3", "T4", "T5+"))
            for key, n in sorted(counts.items()):
                table.writerow((*key, n["items"], totals[key[0]], *(n[i] for i in range(1, 6))))


if __name__ == "__main__":
    main()
