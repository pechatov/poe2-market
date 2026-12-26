"""Offline translation check against a POE2FUN snapshot. No player journal writes."""
import argparse
import csv
from collections import Counter
import gzip
import json
from pathlib import Path
from types import SimpleNamespace

from poe2fun_d.features import numeric
from poe2fun_d.predict import normalize
from poe2_market import inventory as inv
from poe2_market.inventory_ml import adapt, blocks, Evaluator, KINDS


def clipboard(row):
    item = row["item"]
    cls = next(k for k, v in KINDS.items() if v == row["category"])
    lines = ["Item Class: " + cls.title(), "Rarity: Rare", "Example", item["base"], "--------"]
    for key, title in (("armour", "Armour"), ("evasion", "Evasion Rating"), ("energyShield", "Energy Shield")):
        if item["values"][key]:
            lines.append(f"{title}: {item['values'][key]}")
    lines.extend(["--------", f"Item Level: {item['ilvl']}", "--------"])
    for m in item["implicitMods"]:
        lines.extend(["{ Implicit Modifier }", m["description"]])
    for group in blocks(item["explicitMods"]):
        m = group[0]
        source = m["hash"].partition(".")[0]
        origin = "" if source == "explicit" else source.title() + " "
        tier = f" (Tier: {m['tier']})" if m.get("tier") else ""
        lines.append("{ " + origin + (m.get("side") or "Unresolved").title() + " Modifier" + tier + " }")
        lines.extend(z["text"] for z in group)
    if item["corrupted"]:
        lines.extend(["--------", "Corrupted"])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    engine = Evaluator.load()
    diff = Counter()
    with gzip.open(args.snapshot, "rt") as src, args.output.open("w") as target:
        writer = csv.writer(target)
        writer.writerow(["id", "category", "group", "diffs", "reference", "adapter", "changed", "unknown"])
        for line in src:
            x = json.loads(line)
            item = x["item"]
            cat = x["category"]
            text = clipboard(x)
            row, unknown, skipped_implicit, _ = adapt(text, inv.parse(text), engine.catalog)
            # The export lacks attack speed and damage ranges. Isolate affix translation.
            for key in ("dps", "pdps", "edps"):
                row[key] = item["values"][key]
            old = numeric(normalize(x))
            new = numeric(SimpleNamespace(**row))
            cols = engine.model.routes[cat][1]
            changes = [k for k in cols if old.get(k, 0) != new.get(k, 0)]
            assert row["base"] == item["base"] and row["category"] == cat
            diff.update(changes)
            a = engine.model.classify(x)
            b = engine.model.classify(row)
            group = "merged" if item["merged"] else "unresolved" if item["unresolved"] else "resolved"
            writer.writerow([item["id"], cat, group, len(changes), a["score"], b["score"],
                             int(a["ge1"] != b["ge1"]), len(unknown) + len(skipped_implicit)])
    print(diff.most_common(15))


if __name__ == "__main__":
    main()
