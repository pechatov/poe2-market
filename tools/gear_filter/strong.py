"""Explain cheap items scored at least 0.9 and expensive items below the cutoff."""

import argparse
import gzip
import json
from pathlib import Path

import catboost as cb
import numpy as np

from .audit import terms, write
from .features import transform
from .source import archive, split


def analyze(root, directory):
    groups = json.loads((directory / "config.json").read_text())["segments"]
    rows = []
    with (
        archive(root, "1.0.3") as old,
        archive(root, "1.0.4") as new,
        gzip.open(directory / "strong.jsonl.gz", "wt") as f,
        gzip.open(directory / "missed.jsonl.gz", "wt") as rejected,
    ):
        for seg in groups:
            names, _, _, _, _, z, q, rate, src = split(old, new, seg)
            model = cb.CatBoostClassifier().load_model(str(directory / f"{seg}.cbm"))
            cols = model.feature_names_
            _, test = transform(names, z, cols)
            with np.load(directory / f"{seg}.npz") as d:
                score = d["score"]
                np.testing.assert_array_equal(src, d["src"])
                np.testing.assert_allclose(
                    score, model.predict(test, prediction_type="RawFormulaVal")
                )
                confident = score >= max(float(d["cut"]), np.log(9))
                fp = np.flatnonzero(confident & d["cheap"])
                hits = np.flatnonzero(confident & d["costly"])
                cut = float(d["cut"])
                missed = np.flatnonzero(d["costly"] & (score < cut))
            idx = np.concatenate([fp, missed])
            if not len(idx):
                continue
            x = test[idx]
            shap = model.get_feature_importance(
                cb.Pool(x, feature_names=cols), type="ShapValues"
            )
            np.testing.assert_allclose(shap.sum(1), score[idx], atol=1e-6)
            first = np.argmax(shap[: len(fp), :-1], axis=1)
            for j, key in enumerate(cols if len(fp) else []):
                rows.append(
                    {
                        "segment": seg,
                        "feature": key,
                        "strong_fp": len(fp),
                        "strong_hits": len(hits),
                        "top_positive": int(
                            ((first == j) & (shap[: len(fp), j] > 0)).sum()
                        ),
                        "mean_shap": shap[: len(fp), j].mean(),
                        "present_fp": (x[: len(fp), j] != 0).mean(),
                        "present_hits": (test[hits, j] != 0).mean()
                        if len(hits)
                        else None,
                    }
                )
            for k, i in enumerate(idx):
                is_fp = k < len(fp)
                item = {
                    "segment": seg,
                    "source_row": int(src[i]),
                    "price_ex": float(q[i]),
                    "price_div": float(q[i]) / rate,
                    "probability": float(1 / (1 + np.exp(-score[i]))),
                    "cut": float(1 / (1 + np.exp(-cut))),
                    "terms": terms(cols, x[k], shap[k]),
                    "sample": "strong" if is_fp else "missed",
                }
                (f if is_fp else rejected).write(
                    json.dumps(item, ensure_ascii=False) + "\n"
                )
            print(seg, len(fp), flush=True)
    write(
        directory / "strong-features.csv",
        sorted(rows, key=lambda r: (r["segment"], -r["top_positive"])),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("data", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    analyze(args.data, args.directory)
