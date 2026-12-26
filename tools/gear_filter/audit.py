"""Compare false alarms at a fixed decision boundary and a recall-calibrated one."""

import argparse
import csv
import gzip
import json
from pathlib import Path

import numpy as np

from .features import ALLOWED, DROP


def write(path, rows):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def totals(seg, data, mask):
    score, cheap, high = (data[k][mask] for k in ("score", "cheap", "costly"))
    check = score >= data["cut"]
    fp = cheap & check
    return {
        "segment": seg,
        "n": len(score),
        "cheap": cheap.sum(),
        "expensive": high.sum(),
        "reviewed": check.sum(),
        "fp": fp.sum(),
        "missed": (high & ~check).sum(),
        "low_score": (fp & (score < 0)).sum(),
        "strong": (fp & (score >= np.log(9))).sum(),
        "default_fp": (cheap & (score >= 0)).sum(),
        "default_missed": (high & (score < 0)).sum(),
        "default_reviewed": (score >= 0).sum(),
        "overlap": data["overlap"][mask].sum(),
    }


def rate_row(counts):
    c = counts
    ratio = lambda a, b: round(100 * a / b, 4) if b else None
    return dict(
        **c,
        recall=ratio(c["expensive"] - c["missed"], c["expensive"]),
        fpr=ratio(c["fp"], c["cheap"]),
        share_of_fp_below_half=ratio(c["low_score"], c["fp"]),
        share_of_review_cheap=ratio(c["fp"], c["reviewed"]),
        default_recall=ratio(c["expensive"] - c["default_missed"], c["expensive"]),
        default_fpr=ratio(c["default_fp"], c["cheap"]),
    )


def aggregate(rows, name):
    return rate_row(
        {
            "segment": name,
            **{k: sum(r[k] for r in rows) for k in rows[0] if k != "segment"},
        }
    )


def terms(names, values, shap):
    return [
        [names[j], round(float(values[j]), 3), round(float(shap[j]), 5)]
        for j in np.argsort(-np.abs(shap[:-1]))
        if values[j] != 0 or abs(shap[j]) >= 0.05
    ]


def explain(seg, names, d):
    n, r, t = map(int, d["sizes"])
    idx, x, vals = d["idx"], d["x"], d["shap"]
    src, ex, score = d["src"], d["price_ex"], d["score"]
    cut = float(d["cut"])
    price = ex.astype("f8") / float(d["rate"])
    np.testing.assert_allclose(vals.sum(1), score[idx], atol=1e-6)
    fi = d["importance"]
    stats = []
    for j, name in enumerate(names):
        stats.append(
            {
                "segment": seg,
                "feature": name,
                "importance": fi[j],
                "mean_abs_shap": np.abs(vals[:n, j]).mean(),
                "fp_shap": vals[n : n + r, j].mean(),
                "fp_positive_shap": np.maximum(vals[n : n + r, j], 0).mean(),
                "fp_support": (x[n : n + r, j] != 0).sum(),
                "strongest_fp_shap": vals[n + r :, j].mean(),
            }
        )
    examples = []
    for k in range(n, n + r + t):
        i = idx[k]
        assert d["cheap"][i] and score[i] >= cut
        examples.append(
            {
                "segment": seg,
                "source_row": int(src[i]),
                "sample": "random" if k < n + r else "top",
                "price_div": round(float(price[i]), 7),
                "price_ex": round(float(ex[i]), 4),
                "probability": float(1 / (1 + np.exp(-score[i]))),
                "cut": float(1 / (1 + np.exp(-cut))),
                "base": float(vals[k, -1]),
                "terms": terms(names, x[k], vals[k]),
            }
        )
    return stats, examples


def audit(root):
    segments = json.loads((root / "config.json").read_text())["segments"]
    all_groups, unseen, features, examples, params = [], [], [], [], []
    bins = {k: [] for k in ("<0.01", "0.01–0.1", "0.1–0.25", "0.25–0.5")}
    costly_bins = {k: [] for k in ("(3,10]", "(10,50]", ">50")}
    missed = []
    with gzip.open(root / "false-positives.csv.gz", "wt", newline="") as stream:
        w = csv.writer(stream)
        w.writerow(
            ["segment", "source_row", "price_ex", "price_div", "score", "threshold"]
        )
        for seg in segments:
            cfg = json.loads((root / f"{seg}.json").read_text())
            cols = cfg["features"]
            assert cfg["init"] == {"iterations": 1000} and cfg["trees"] == 1000
            assert not DROP.intersection(cols)
            assert all(k[7:] in ALLOWED for k in cols if k.startswith("pseudo."))
            opts = cfg["resolved"]
            params.append(
                dict(
                    segment=seg,
                    trees=cfg["trees"],
                    **{
                        k: opts[k]
                        for k in (
                            "iterations",
                            "learning_rate",
                            "depth",
                            "random_seed",
                            "loss_function",
                            "l2_leaf_reg",
                        )
                    },
                )
            )
            with np.load(root / f"{seg}.npz") as d:
                score, cut, cheap = d["score"], float(d["cut"]), d["cheap"]
                all_groups.append(totals(seg, d, np.ones(len(score), dtype=bool)))
                unseen.append(totals(seg, d, ~d["overlap"]))
                src, ex, rate = d["src"], d["price_ex"], float(d["rate"])
                edges = np.array([0.01 * rate, 0.1 * rate, 0.25 * rate], dtype="f4")
                ids = np.searchsorted(edges, ex, side="right")
                for j, rows in enumerate(bins.values()):
                    rows.append(totals(seg, d, cheap & (ids == j)))
                high = d["costly"]
                boundaries = np.array([10 * rate, 50 * rate], dtype="f4")
                price_group = np.searchsorted(boundaries, ex, side="left")
                for j, rows in enumerate(costly_bins.values()):
                    rows.append(totals(seg, d, high & (price_group == j)))
                for i in np.flatnonzero(high & (score < cut)):
                    missed.append(
                        {
                            "segment": seg,
                            "source_row": src[i],
                            "price_ex": ex[i],
                            "price_div": float(ex[i]) / rate,
                            "score": 1 / (1 + np.exp(-score[i])),
                            "threshold": 1 / (1 + np.exp(-cut)),
                        }
                    )
                stats, sample = explain(seg, cols, d)
                features.extend(stats)
                examples.extend(sample)
                fp = np.flatnonzero(cheap & (score >= cut))
                threshold = round(float(1 / (1 + np.exp(-cut))), 10)
                prob = 1 / (1 + np.exp(-score[fp]))
                w.writerows(
                    (
                        seg,
                        src[i],
                        float(ex[i]),
                        float(ex[i]) / rate,
                        round(float(s), 10),
                        threshold,
                    )
                    for i, s in zip(fp, prob)
                )
    summary = [aggregate(all_groups, "all"), aggregate(unseen, "no_overlap")]
    write(root / "summary.csv", summary)
    write(root / "categories.csv", [rate_row(r) for r in all_groups])
    write(root / "prices.csv", [aggregate(rows, name) for name, rows in bins.items()])
    write(
        root / "expensive.csv",
        [aggregate(rows, name) for name, rows in costly_bins.items()],
    )
    if missed:
        write(root / "missed.csv", sorted(missed, key=lambda r: -r["price_div"]))
    write(root / "params.csv", params)
    write(
        root / "importance.csv",
        sorted(features, key=lambda r: (r["segment"], -r["mean_abs_shap"])),
    )
    with gzip.open(root / "examples.jsonl.gz", "wt") as f:
        for r in examples:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(summary[0])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    audit(parser.parse_args().directory)
