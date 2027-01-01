"""Build an offline copy of the affix editor with optional, local inventory examples."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from poe2_market import inventory as inv


EDITOR = Path(__file__).with_name("affix-tiers.html")
# Order the equipment selector by slot. Keys match the clipboard parser.
KINDS = {
    "boots": "Сапоги", "gloves": "Перчатки", "helmets": "Шлемы", "body armours": "Нагрудники",
    "rings": "Кольца", "amulets": "Амулеты", "belts": "Пояса", "jewels": "Самоцветы",
    "quivers": "Колчаны", "foci": "Фокусы", "shields": "Щиты", "bucklers": "Баклеры",
    "crest shields": "Гербовые щиты", "targes": "Круглые щиты", "tower shields": "Башенные щиты",
    "bows": "Луки", "crossbows": "Арбалеты", "wands": "Жезлы", "staves": "Посохи",
    "sceptres": "Скипетры", "quarterstaves": "Боевые посохи", "daggers": "Кинжалы",
    "spears": "Копья", "claws": "Когти", "flails": "Цепы", "talismans": "Талисманы",
    "traps": "Ловушки", "traptools": "Traptools",
    "one hand swords": "Одноручные мечи", "two hand swords": "Двуручные мечи",
    "one hand axes": "Одноручные топоры", "two hand axes": "Двуручные топоры",
    "one hand maces": "Одноручные булавы", "two hand maces": "Двуручные булавы",
}


def grades(weights, config):
    result = []
    for tier, points in enumerate(weights, 1):
        if points <= 0 or tier >= 5:
            grade = "C"
        elif tier > config["craft_max_tier"] or points < config["craft_min_points"]:
            grade = "B"
        elif tier <= 2 and points >= config["craft_affix"]:
            grade = "S"
        else:
            grade = "A"
        result.append(grade)
    return "".join(result)


def catalogue(profile):
    config, entries, _ = profile
    groups = {}
    for kind, label in KINDS.items():
        tags = []
        if kind in inv.ATTACK:
            tags.append("attack")
        if kind in inv.SHIELDS:
            tags.append("shields")
        groups[kind] = [label, tags, sorted(inv.affix_focus(kind, config))]
    scope = {"*", "attack", *KINDS}
    rows = [[key, label, classes, pattern.pattern, grades(weights, config)]
            for key, classes, pattern, weights, label in entries if scope.intersection(classes)]
    return dict(kinds=groups, rows=rows, ilvl=config["craft_ilvl"],
                premium=config["craft_affix"], useful=config["craft_min_points"],
                maxTier=config["craft_max_tier"])


def journal(path, profile):
    """Only transfer item facts needed for the replay. Omit dates, notes, prices and raw text."""
    items = []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for text, in db.execute("SELECT item_text FROM evaluations GROUP BY item_text ORDER BY max(id) DESC"):
            item = inv.evaluate(text, profile, use_market=False)
            if not item.get("craft"):
                continue
            mods = [[m["id"], m["tier"], m["side"][0]] for m in item["mods"]]
            items.append([item["kind"], item["base"], item["name"] if item["rarity"] == "Rare" else "",
                          item["ilvl"], mods, item["craft_candidate"]])
    return items


def embed(html, key, data):
    first = html.index(">", html.index(f'<script id="{key}"')) + 1
    last = html.index("</script>", first)
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    return html[:first] + encoded + html[last:]


def render(profile, history=None):
    html = embed(EDITOR.read_text(encoding="utf-8"), "catalogue", catalogue(profile))
    if history is not None:
        html = embed(html, "history", journal(history, profile))
    return html


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--journal", action="store_true", help="Include examples from the local inventory")
    args = parser.parse_args()
    if args.output.resolve() == EDITOR.resolve():
        parser.error("Choose a separate output file")
    if args.journal and EDITOR.parent.parent in args.output.resolve().parents:
        parser.error("Keep the personal copy outside the repository")
    os.umask(0o077)
    html = render(inv.rules(), inv.DATABASE if args.journal else None)
    args.output.write_text(html, encoding="utf-8")


if __name__ == "__main__":
    main()
