"""Train and audit the gear filter. Run as python -m tools.gear_filter.train."""

import argparse
import csv
import json
import platform
import sys
import time
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory

import catboost as cb
import numpy as np

from .features import transform
from .source import DIGESTS, archive, keys, segments, split


def evaluate(scores, threshold, cheap, expensive):
    check = scores >= threshold
    return {
        "reviewed": int(check.sum()),
        "false_positives": int((cheap & check).sum()),
        "missed": int((expensive & ~check).sum()),
    }


def fit(old, new, seg, out):
    start = time.perf_counter()
    names, x, p, rate, train, z, q, new_rate, src = split(old, new, seg)
    cols, xx = transform(names, x[train])
    _, cal = transform(names, x[~train], cols)
    _, test = transform(names, z, cols)
    label = p[train] >= np.float32(0.5 * rate)
    high = p[~train] > np.float32(3 * rate)
    cheap = q < np.float32(0.5 * new_rate)
    costly = q > np.float32(3 * new_rate)
    # Logging goes to a temporary directory. Only the number of trees is configured.
    model = cb.CatBoostClassifier(iterations=1000)
    with TemporaryDirectory() as tmp, chdir(tmp):
        model.fit(cb.Pool(xx, label.astype("i1"), feature_names=cols), verbose=False)
    model.save_model(str(out / f"{seg}.cbm"))
    saved = cb.CatBoostClassifier().load_model(str(out / f"{seg}.cbm"))
    if saved.tree_count_ != 1000 or saved.feature_names_ != cols:
        raise ValueError(f"Checkpoint mismatch for {seg}")
    params = saved.get_all_params()
    (out / f"{seg}.json").write_text(
        json.dumps(
            {
                "features": cols,
                "init": model.get_params(),
                "resolved": params,
                "trees": saved.tree_count_,
            },
            indent=2,
        )
    )
    valid = saved.predict(cal, prediction_type="RawFormulaVal")
    cut = np.quantile(valid[high], 0.01, method="lower")
    score = saved.predict(test, prediction_type="RawFormulaVal")
    overlap = np.isin(keys(test), keys(np.vstack([xx, cal])))
    fp = np.flatnonzero(cheap & (score >= cut))
    rng = np.random.default_rng(627)
    sample = rng.choice(len(q), min(len(q), 512), replace=False)
    random_fp = rng.choice(fp, min(len(fp), 256), replace=False)
    best_fp = fp[np.argsort(-score[fp])[:25]]
    # Include both a representative sample and the most confident errors.
    idx = np.concatenate([sample, random_fp, best_fp])
    shap = saved.get_feature_importance(
        cb.Pool(test[idx], feature_names=cols), type="ShapValues"
    )
    np.testing.assert_allclose(shap.sum(axis=1), score[idx], atol=1e-6)
    fi = saved.get_feature_importance(type="PredictionValuesChange")
    np.savez_compressed(
        out / f"{seg}.npz",
        score=score,
        cut=cut,
        cheap=cheap,
        costly=costly,
        overlap=overlap,
        src=src,
        price=q / new_rate,
        price_ex=q,
        rate=new_rate,
        idx=idx,
        sizes=[len(sample), len(random_fp), len(best_fp)],
        x=test[idx],
        shap=shap,
        importance=fi,
    )
    row = dict(
        segment=seg,
        train=int(train.sum()),
        calibration=int((~train).sum()),
        test=len(q),
        cheap=int(cheap.sum()),
        costly=int(costly.sum()),
        features=len(cols),
        cut_logit=cut,
        cut_probability=1 / (1 + np.exp(-cut)),
        trees=saved.tree_count_,
        learning_rate=params["learning_rate"],
        overlap=int(overlap.sum()),
        **evaluate(score, cut, cheap, costly),
    )
    row.update(
        {"default_" + k: v for k, v in evaluate(score, 0, cheap, costly).items()}
    )
    row["seconds"] = round(time.perf_counter() - start, 3)
    print(
        seg,
        len(q),
        "FP",
        len(fp),
        "seconds",
        row["seconds"],
        "SHAP",
        [cols[i] for i in np.argsort(-np.abs(shap[: len(sample), :-1]).mean(0))[:3]],
        flush=True,
    )
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("data", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--segment", action="append")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    with archive(args.data, "1.0.3") as old, archive(args.data, "1.0.4") as new:
        selected = args.segment or list(segments(new))
        if not set(selected) <= set(segments(new)) or len(set(selected)) != len(
            selected
        ):
            parser.error("Select each supported gear segment once")
        config = {
            "args": sys.argv,
            "inputs": DIGESTS,
            "split_seed": 42,
            "shap_seed": 627,
            "iterations": 1000,
            "catboost": cb.__version__,
            "numpy": np.__version__,
            "python": platform.python_version(),
            "cpu": platform.processor(),
            "segments": selected,
        }
        (out / "config.json").write_text(json.dumps(config, indent=2))
        with (out / "metrics.csv").open("w", newline="") as stream:
            writer = None
            for segment in selected:
                row = fit(old, new, segment, out)
                if writer is None:
                    writer = csv.DictWriter(stream, fieldnames=row)
                    writer.writeheader()
                writer.writerow(row)
                stream.flush()


if __name__ == "__main__":
    main()
