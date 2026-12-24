"""Shared format of a complete PoE 2 economy snapshot."""

import math

EXCHANGE = [
    "Currency",
    "Fragments",
    "Abyss",
    "UncutGems",
    "LineageSupportGems",
    "Essences",
    "SoulCores",
    "Idols",
    "Runes",
    "Ritual",
    "Expedition",
    "Delirium",
    "Breach",
    "Verisium",
    "Forgemarks",
]
EQUIPMENT = [
    "UniqueWeapons",
    "UniqueArmours",
    "UniqueAccessories",
    "UniqueFlasks",
    "UniqueCharms",
    "UniqueJewels",
    "UniqueSanctumRelics",
    "UniqueTablets",
    "PrecursorTablets",
]
GROUPS = EXCHANGE + EQUIPMENT
COLUMNS = (
    "category",
    "item_id",
    "base",
    "name",
    "variant",
    "corrupted",
    "listings",
    "unit_ex",
)
TABLE = """
CREATE TABLE prices (
    category TEXT NOT NULL, item_id TEXT NOT NULL, base TEXT NOT NULL, name TEXT NOT NULL,
    variant TEXT NOT NULL, corrupted INTEGER NOT NULL, listings INTEGER, unit_ex REAL
);
CREATE INDEX by_item ON prices(base, name);
CREATE TABLE metadata (league TEXT PRIMARY KEY, stamp INTEGER, rates TEXT, counts TEXT);
"""


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def validate(doc):
    if doc["version"] != 1 or not isinstance(doc["league"], str) or not doc["league"]:
        raise ValueError("Unsupported snapshot")
    if type(doc["stamp"]) is not int or doc["stamp"] <= 0:
        raise ValueError("Invalid timestamp")
    rates = doc["rates"]
    if (
        rates["exalted"] != 1
        or not all(positive(rates[k]) for k in ("divine", "chaos"))
        or not all(map(positive, rates.values()))
    ):
        raise ValueError("Invalid exchange rates")
    counts = dict.fromkeys(GROUPS, 0)
    for category, ident, base, name, variant, corrupted, listings, price in doc["rows"]:
        if (
            not all(
                isinstance(v, str) and len(v) < 512
                for v in (ident, base, name, variant)
            )
            or not ident
            or not (name or base)
        ):
            raise ValueError(f"Invalid record in {category}")
        if corrupted not in (0, 1) or (
            listings is not None and (type(listings) is not int or listings < 0)
        ):
            raise ValueError(f"Bad listing in {category}")
        if price is not None and not positive(price):
            raise ValueError(f"Bad price in {category}")
        counts[category] += 1
    if (
        doc["counts"] != counts
        or not counts["Currency"]
        or not any(counts[g] for g in EQUIPMENT)
    ):
        raise ValueError("Incomplete price snapshot")
