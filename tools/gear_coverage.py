"""List the locally supported equipment bases and the available asking-price samples."""
import csv
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from poe2_market import inventory as inv
from poe2_market import inventory_market as market


def coverage():
    league = inv.rules()[0]["league"]
    offers = {}
    if market.MARKET.is_file():
        with market.read_only(market.MARKET) as db:
            if db.execute("SELECT 1 FROM metadata WHERE league=?", (league,)).fetchone():
                for base, count, corrupt, batch in db.execute(
                        "SELECT base,count(*),sum(corrupted),max(batch) FROM asks "
                        "WHERE stamp BETWEEN ? AND ? GROUP BY base", (time.time() - market.AGE, time.time())):
                    offers[base] = count - corrupt, corrupt, batch
    bases = inv.base_catalog()
    for base in sorted(bases, key=lambda k: (bases[k]["kind"], k)):
        row = bases[base]
        yield (base, row["kind"], row["level"], *offers.pop(base.casefold(), (0, 0, "")),
               row.get("samples", 0), "|".join(row.get("preferred", [])))
    for base, values in sorted(offers.items()):
        yield base, "", "", *values, 0, ""


if __name__ == "__main__":
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("base", "class", "drop_level", "uncorrupted", "corrupted", "batch", "build_samples", "top_affixes"))
    writer.writerows(coverage())
