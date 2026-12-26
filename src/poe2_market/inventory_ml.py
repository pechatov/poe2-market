"""Translate advanced English item text to the POE2FUN D feature schema."""
from collections import Counter, defaultdict
import gzip
import json
import logging
import os
from pathlib import Path
import re
import time
from types import SimpleNamespace

from . import inventory as inv

HOME = Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local/share")) / "exile-ui-ml"
CATALOG = HOME / "families.json"
MODE = inv.CUSTOM / "inventory-mode"
KINDS = {
    "amulets": "Amulet", "belts": "Belt", "body armours": "Body Armour", "boots": "Boots",
    "bows": "Bow", "crossbows": "Crossbow", "daggers": "Dagger", "foci": "Focus",
    "gloves": "Gloves", "helmets": "Helmet", "jewels": "Jewel", "one hand swords": "One Hand Sword",
    "quarterstaves": "Quarterstaff", "quivers": "Quiver", "rings": "Ring", "sceptres": "Sceptre",
    "spears": "Spear", "staves": "Staff", "tablets": "Tablet", "precursor tablets": "Tablet",
    "talismans": "Talisman", "traps": "Trap", "traptools": "Trap", "two hand maces": "Two Hand Mace",
    "two hand swords": "Two Hand Sword", "wands": "Wand", "waystones": "Waystone",
}
WEAPONS = {KINDS[k] for k in inv.ATTACK if k in KINDS}
BLOCK = re.compile(r"(?m)^\{ *([^}\n]+)\}\s*\n((?:(?!\{|--------)[^\n]+(?:\n|$))+)")
NUMBER = re.compile(r"\d+(?:\.\d+)?")
MARKUP = re.compile(r"\[([^\[\]]+)\]")


def normalize(text):
    text = MARKUP.sub(lambda m: m[1].split("|")[-1], text)
    return " ".join(inv.market.ROLL.sub("", text).lower().split())


def lookup_keys(category, tier, source, lines):
    shape = "|".join(sorted(NUMBER.sub("#", normalize(x)).lstrip("+") for x in lines))
    for token, origin in ((tier, source), (tier, "*"), (tier[0], source), (tier[0], "*")):
        yield f"{category}:{token}:{origin}:{shape}"


def blocks(mods):
    grouped = defaultdict(list)
    for index, mod in enumerate(mods):
        grouped[mod.get("modId") or index].append(mod)
    return grouped.values()


def identity_for(candidates):
    # An unresolved row can carry the stat hash of a fully resolved family.
    resolved = {v for v in candidates if v[0]}
    known = resolved or candidates
    return next(iter(known)) if len(known) == 1 else None


def build_catalog(snapshot, destination):
    # Only the shape of a modifier and its mapping are kept. No prices or item IDs.
    choices = defaultdict(set)
    bases = defaultdict(set)
    implicit = defaultdict(set)
    with gzip.open(snapshot, "rt", encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            cat, item = row["category"], row["item"]
            bases[cat].add(item["base"])
            for mod in item["implicitMods"]:
                implicit[cat].add(NUMBER.sub("#", normalize(mod["description"])).lstrip("+"))
            for group in blocks(item["explicitMods"]):
                first = group[0]
                tier = first["rawTier"]
                if not isinstance(tier, str):
                    continue
                source = first["hash"].split(".")[0]
                identity = (first.get("family"), None if first.get("family") else first["hash"].partition(".")[2])
                for key in lookup_keys(cat, tier, source, [m["text"] for m in group]):
                    choices[key].add(identity)
    if set(bases) != set(KINDS.values()):
        raise ValueError("Unexpected POE2FUN categories")
    catalog = dict(bases={k: sorted(v) for k, v in bases.items()},
                   implicit={k: sorted(v) for k, v in implicit.items()},
                   mapping={k: identity_for(v) for k, v in choices.items()})
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_suffix(".tmp")
    tmp.write_text(json.dumps(catalog, ensure_ascii=False, sort_keys=True))
    tmp.replace(destination)


def adapt(text, item, catalog):
    category = KINDS[item["kind"]]
    text = inv.clean(text)
    explicit, implicit = [], []
    unknown_explicit, skipped_implicit, issues = [], [], []
    counts = Counter()
    for desc, body in BLOCK.findall(text):
        if re.search(r"\bImplicit Modifier\b", desc, re.I):
            line = normalize(body)
            if NUMBER.sub("#", line).lstrip("+") in catalog["implicit"].get(category, ()):
                implicit.append(dict(description=line))
            else:
                skipped_implicit.append(line)
    for index, mod in enumerate(item["mods"]):
        side, tier = mod["side"], mod["tier"]
        counts[side] += 1
        if not tier:
            issues.append("missing_tier")
        raw = side[0].upper() + str(tier) if tier else None
        lines = [normalize(line) for line in mod["text"].splitlines() if line.strip()]
        source = next((k for k in ("crafted", "fractured", "desecrated")
                       if mod["modifier"].lower().startswith(k)), "explicit")
        identity = None
        if raw:
            for key in lookup_keys(category, raw, source, lines):
                if key in catalog["mapping"]:
                    identity = catalog["mapping"][key]
                    break
        if not identity:
            unknown_explicit.extend(lines)
        for line in lines:
            entry = dict(text=line, modId=str(index), side=side, tier=tier, rawTier=raw)
            if identity:
                family, stat = identity
                if family:
                    entry["family"] = family
                elif stat:
                    entry["hash"] = source + "." + stat
            explicit.append(entry)
    if not explicit or not item["ilvl"]:
        issues.append("incomplete_item")
    if len(item["mods"]) != len(re.findall(r"(?im)^\{[^}\n]*\b(?:Prefix|Suffix) Modifier\b", text)):
        issues.append("incomplete_blocks")
    slots = 2 if category == "Jewel" else 3
    prefix, suffix = slots-counts["prefix"], slots-counts["suffix"]
    if category in ("Waystone", "Tablet") or min(prefix, suffix) < 0:
        prefix = suffix = None
    energy, armour, evasion = inv.defences(text)
    dps = inv.weapon_dps(text) if category in WEAPONS else None
    if category in WEAPONS and not dps:
        issues.append("missing_dps")
    row = dict(category=category, base=item["base"], ilvl=item["ilvl"], rarity="rare",
               corrupted=bool(re.search(r"(?im)^Corrupted$", text)),
               free_prefix=prefix, free_suffix=suffix, energyShield=energy, armour=armour, evasion=evasion,
               dps=dps and dps["total"], pdps=dps and dps["physical"], edps=dps and dps["elemental"],
               implicit_json=implicit, explicit_json=explicit)
    return row, unknown_explicit, skipped_implicit, sorted(set(issues))


class Evaluator:
    def __init__(self, model, catalog):
        self.model = model
        self.catalog = catalog

    @classmethod
    def load(cls):
        from poe2fun_d import Filter
        catalog = json.loads(CATALOG.read_text())
        model = Filter()
        if set(model.routes) != set(catalog["bases"]):
            raise ValueError("Model and catalog categories differ")
        return cls(model, catalog)

    def evaluate(self, text, item):
        from poe2fun_d.features import numeric
        start = time.perf_counter()
        row, unknown_explicit, skipped_implicit, issues = adapt(text, item, self.catalog)
        category = row["category"]
        values = numeric(SimpleNamespace(**row))
        columns = self.model.routes[category][1]
        features = {k: v for k, v in values.items() if k in columns}
        if "base" in columns:
            features["base"] = row["base"]
        result = self.model.classify(row)
        if result["ge1"] is None:
            issues.append(result["reason"])
        color = "green" if result["ge1"] else "red"
        # A partially parsed item must never be discarded based on missing inputs.
        if issues or (unknown_explicit and color == "red"):
            color = "gray"
        return dict(**result, color=color, category=category, normalized=row,
                    features=features, unknown_modifiers=skipped_implicit + unknown_explicit,
                    skipped_implicit=skipped_implicit, issues=issues,
                    base_seen=row["base"] in self.catalog["bases"][category],
                    parser_complete=not (issues or unknown_explicit),
                    elapsed_ms=round((time.perf_counter()-start)*1000, 3))


class Router:
    """Legacy, shadow and active modes share the same journal and frame renderer."""
    def __init__(self):
        self.model = None
        self.mode = "legacy"

    def reload(self):
        try:
            mode = MODE.read_text().strip()
        except FileNotFoundError:
            mode = "legacy"
        except OSError:
            logging.exception("Cannot read inventory mode")
            mode = "legacy"
        self.mode = mode if mode in ("shadow", "catboost") else "legacy"
        if self.mode != "legacy" and self.model is None:
            try:
                self.model = Evaluator.load()
            except Exception:
                logging.exception("CatBoost unavailable, keeping legacy inventory rules")

    def evaluate(self, text, profile):
        item = inv.evaluate(text, profile)
        if self.mode == "legacy" or item["rarity"] not in ("Rare", "Magic"):
            return item
        ml = dict(mode=self.mode, model="poe2fun-d-1.0.0", legacy_color=item["color"])
        item["ml"] = ml
        if item["rarity"] != "Rare" or item["kind"] not in KINDS:
            ml.update(reason="legacy")
            return item
        if item["unidentified"]:
            ml.update(reason="unidentified", color="gray")
        elif self.model is None:
            ml.update(reason="unavailable")
            return item
        else:
            try:
                ml.update(self.model.evaluate(text, item))
            except Exception:
                logging.exception("Failed to score inventory item")
                ml.update(reason="invalid_item", color="gray")
        ml["review"] = ml["color"] != "red"
        if self.mode == "catboost":
            ml["legacy_range"] = item["divine_range"]
            ml["legacy_estimate"] = item["estimate"]
            item["estimate"] = {"source": ml["model"], "review": ml["review"]}
            item["color"] = ml["color"]
            item["divine_range"] = {"red": [0, 1], "green": [1, None], "gray": None}[ml["color"]]
        return item


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--output", type=Path, default=CATALOG)
    args = parser.parse_args()
    build_catalog(args.snapshot, args.output)
