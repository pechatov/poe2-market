"""Read checked StashSage mobile archives without loading third-party executables."""

import hashlib
import json
from zipfile import ZipFile

import numpy as np

DIGESTS = {
    "1.0.3": "1396ae67e486fd851aa0be4fb6415d48a62089af74087b09fcf54ceb0d24e795",
    "1.0.4": "ae7c022e6b329f19c2bca2d5cbaa46d8ebd0dc5102afc3918df9c32091a32fbe",
}
BASE = "assets/models/conquerors-of-wraeclast/"


def archive(root, version):
    path = root / f"stashsage-mobile-pack-{version}.zip"
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != DIGESTS[version]:
            raise ValueError(f"Unexpected snapshot {path}")
    return ZipFile(path)


def segments(z):
    # Trap is unchanged. Bucklers duplicate the evasion shield cohort.
    skip = {"trap", "buckler_ev_only", "ruby", "sapphire", "diamond", "emerald"}
    for path in z.namelist():
        if path.startswith(BASE) and path.endswith("/model.json"):
            seg = path.split("/")[-2]
            if seg not in skip and not seg.startswith(
                ("waystone_", "tablet_", "time-lost_")
            ):
                yield seg


def read(z, segment):
    folder = BASE + segment + "/"
    meta = json.loads(z.read(folder + "model.json"))["knn"]
    rates = meta["training_conversion_snapshot"]["conversions"]
    names = meta["features"]
    x = np.frombuffer(z.read(folder + "knn.f32"), "<f4").reshape(
        meta["rows"], len(names)
    )
    price = np.frombuffer(z.read(folder + "prices.f32"), "<f4")
    if len(price) != len(x) or not np.isfinite(price).all() or (price < 0).any():
        raise ValueError(segment)
    x = x / np.asarray(meta["sqrt_weights"]) * meta["scale"] + meta["mean"]
    x = np.round(x, 3).astype("f4")
    x[x == 0] = 0  # Canonicalize negative zero for bytewise comparisons.
    valid = price > 0
    return names, x[valid], price[valid], rates["divine"], np.flatnonzero(valid)


def keys(matrix):
    a = np.ascontiguousarray(matrix)
    return a.view("V" + str(a.strides[0])).ravel()


def split(old, new, segment):
    a, x, p, rate, _ = read(old, segment)
    b, z, q, new_rate, idx = read(new, segment)
    names = sorted(set(a) & set(b))
    x = x[:, [a.index(k) for k in names]]
    z = z[:, [b.index(k) for k in names]]
    _, group = np.unique(keys(x), return_inverse=True)
    train = np.random.default_rng(42).random(group.max() + 1)[group.ravel()] < 0.8
    keep = ~np.isin(keys(z), keys(x))
    return names, x, p, rate, train, z[keep], q[keep], new_rate, idx[keep]
