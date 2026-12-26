"""Build the numeric feature matrix used by the rare gear filter."""

import numpy as np

ELEMENTS = ("fire", "cold", "lightning")
ATTRIBUTES = ("strength", "dexterity", "intelligence")
DIRECT = {
    "total_energy_shield": "# to maximum energy shield",
    "increased_energy_shield": "#% increased maximum energy shield",
    "increased_movement_speed": "#% increased movement speed",
}
ALLOWED = set(DIRECT) | {
    "total_elemental_resistance",
    "maximum_elemental_resistance",
    "total_chaos_resistance",
    "total_resistance",
    "total_attributes",
    "total_life",
    "total_mana",
}
ALL_MAXIMUM = (
    "#% to all maximum elemental resistances",
    "#% to all maximum resistances",
)
DROP = {
    *ALL_MAXIMUM,
    "#% to all elemental resistances",
    "# to all attributes",
    "# to maximum life",
    "# to maximum mana",
    *DIRECT.values(),
    *("#% to " + element + " resistance" for element in (*ELEMENTS, "chaos")),
    *("#% to maximum " + el + " resistance" for el in (*ELEMENTS, "chaos")),
    *("# to " + attr for attr in ATTRIBUTES),
    *("#% increased " + attr for attr in ATTRIBUTES),
}


def transform(names, matrix, schema=None):
    raw = dict(zip(names, matrix.T, strict=True))
    zero = np.zeros(len(matrix), dtype="f4")

    def get(name):
        return raw.get(name, zero)

    elemental = sum(get(f"#% to {el} resistance") for el in ELEMENTS)
    elemental = elemental + 3 * get("#% to all elemental resistances")
    maximum = sum(get(f"#% to maximum {el} resistance") for el in ELEMENTS)
    maximum = maximum + 3 * sum(get(key) for key in ALL_MAXIMUM)
    chaos = get("#% to chaos resistance")
    common = get("# to all attributes")
    totals = {
        "total_elemental_resistance": elemental,
        "maximum_elemental_resistance": maximum,
        "total_chaos_resistance": chaos,
        "total_resistance": elemental + chaos,
        "total_attributes": sum(get(f"# to {attr}") for attr in ATTRIBUTES)
        + 3 * common,
        "total_life": get("# to maximum life") + 2 * (get("# to strength") + common),
        "total_mana": get("# to maximum mana")
        + 2 * (get("# to intelligence") + common),
        **{key: get(name) for key, name in DIRECT.items()},
    }
    cols = {
        k: v for k, v in raw.items() if k not in DROP and not k.startswith("pseudo.")
    }
    cols.update({"pseudo." + k: v for k, v in totals.items()})
    # Previously saved models used these two global modifiers directly.
    if schema is not None:
        for key in ALL_MAXIMUM:
            if key in schema:
                cols[key] = get(key)
    if schema is None:
        schema = []
        seen = set()
        for name, column in cols.items():
            key = column.tobytes()
            if key not in seen and column.min() != column.max():
                schema.append(name)
                seen.add(key)
    return schema, np.column_stack([cols[k] for k in schema])
