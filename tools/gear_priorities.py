"""Build base-specific preferences from RePoE and PoB Redux (see docs/gear/report.md)."""
import collections
import csv
import json
import sys
from pathlib import Path

import gear_study as study

inv = study.inv
ROOT = Path(__file__).resolve().parents[1]


def derive(bases, mods):
    inv.CUSTOM = inv.ROOT
    entries = inv.rules()[1]
    table = study.catalog(mods)[0]
    catalog = {}
    counts = collections.defaultdict(collections.Counter)
    for row in json.loads(bases.read_text()).values():
        if row.get("release_state") != "released" or not row.get("name"):
            continue
        cls = row["item_class"]
        kind = {"Map": "waystones", "TowerAugmentation": "tablets", "UtilityFlask": "charms",
                "LifeFlask": "life flasks", "ManaFlask": "mana flasks",
                **study.CLASSES}.get(cls, cls.lower() + "s")
        if kind not in inv.EQUIPMENT:
            continue
        defence = [k for k in ("armour", "energy_shield", "evasion") if row["properties"].get(k)]
        catalog[row["name"]] = dict(kind=kind, level=row.get("drop_level") or 0, defence=defence)
    with (ROOT / "docs/gear/gear.csv").open() as src:
        for row in csv.DictReader(src):
            base, kind = row["base"], row["kind"]
            if row["split"] != "fit" or base not in catalog or not row["affixes"]:
                continue
            groups = {"*", kind}
            if kind in inv.ATTACK:
                groups.add("attack")
            if kind in inv.SHIELDS:
                groups.add("shields")
            observed = set()
            for affix in row["affixes"].split("|"):
                code, tier = affix.rsplit(":T", 1)
                if int(tier) > 2 or code not in table:
                    continue
                for key, classes, pattern, weights, _ in entries:
                    if not groups.isdisjoint(classes) and any(pattern.search(line) for line in table[code][-1]):
                        if weights[int(tier)-1] > 0:
                            observed.add(key)
                        break
            counts[base].update(observed)
            counts[base]["samples"] += 1
    for base, counts_for_base in counts.items():
        n = counts_for_base.pop("samples")
        catalog[base].update(samples=n, preferred=sorted(key for key, m in counts_for_base.items()
                                                        if m >= 3 and m / n >= .20))
    return catalog


if __name__ == "__main__":
    entries = derive(*map(Path, sys.argv[1:]))
    print("{\n" + ",\n".join("  " + json.dumps(k) + ": " + json.dumps(entries[k]) for k in sorted(entries)) + "\n}")
