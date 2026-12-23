"""Offline recognition and rendering for a single, user-requested Favours frame."""

import hashlib
import io
import json
import logging
import math
import os
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cached_property, lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps
from PIL.PngImagePlugin import PngInfo

from favours_history import History, summarize
from favours_market import (
    CACHE,
    RATE_TTL,
    Market,
    Trade,
    TradeError,
    TradeWait,
    catalogue,
    icon_path,
    warm,
)

log = logging.getLogger(__name__)
PITCH = 70.25
GRID = (843, 703)
KEY = (128, 0, 128)
GOLD = "#ffc76c"
GREEN = "#7ae6a6"
MUTED = "#abafbb"
SAMPLES = (
    Path(os.getenv("XDG_STATE_HOME", Path.home() / ".local/state"))
    / "exile-ui/favours-icons"
)


@dataclass
class Offer:
    x: int
    y: int
    w: int
    h: int
    base: str = ""
    name: str = ""
    group: str = ""
    count: int = 1
    price: float | None = None
    source: str = "pending"
    sellers: int = 0
    retry_at: float = 0
    retries: int = 0
    cached: bool = False
    quote_source: str = ""

    @property
    def total_ex(self):
        if self.base and self.count and self.price:
            return self.count * self.price
        return None

    @property
    def cells(self):
        return {
            (x, y)
            for x in range(self.x, self.x + self.w)
            for y in range(self.y, self.y + self.h)
        }

    @property
    def item(self):
        return self.base, self.name, self.group


def deferred_frame(tile):
    """A deferred reward has a continuous gold or grey rim on all four sides."""
    green = tile.getchannel("G")

    def lined(image):
        w, h = image.size
        for start in (2, h - 7):
            band = image.crop((0, start, w, start + 5)).tobytes()
            if not any(
                sum(v >= 60 for v in band[i : i + w]) >= w * 0.72
                for i in range(0, len(band), w)
            ):
                return False
        return True

    return lined(green) and lined(green.transpose(Image.Transpose.TRANSPOSE))


class Icon:
    def __init__(self, im, w, h, framed=False):
        self.small = im.resize((18 * w, 18 * h), Image.Resampling.BILINEAR)
        self.framed = framed
        self.vectors = {}

    @cached_property
    def sockets(self):
        """Find the dark inset and bright rim of an empty equipment socket."""
        width, height = self.small.size
        if height < 36:
            return ()
        green = self.small.getchannel("G").load()
        centers = []
        # Socket centres fall on half-cell steps. At this scale the rim
        # has a radius of six pixels, with the highlight on the upper edge.
        for y in range(9, height, 9):
            for x in range(9, width, 9):
                if not 7 <= green[x, y] <= 35:
                    continue
                if not all(green[x + i, y - 6] >= 50 for i in (-2, 0, 2)):
                    continue
                if not all(
                    5 <= green[x + i, y + j] <= 48
                    for i in (-2, 0, 2)
                    for j in (-2, 0, 2)
                ):
                    continue
                if all(
                    max(green[x + i, y + j] for i in offsets for j in (-2, -1, 0)) >= 45
                    for offsets in ((-7, -6, -5), (4, 5, 6))
                ):
                    centers.append((x, y))
        return tuple(centers)

    def vector(self, framed):
        if framed not in self.vectors:
            self.vectors[framed] = vector(self.small, framed)
        return self.vectors[framed]


def vector(small, framed):
    # Match the same pixels on both sides. The defer seal extends farther
    # into the artwork than the ordinary bottom-right corner ornament.
    edge, corner = (2, 7) if framed else (1, 5)
    width, height = small.size
    pixels = small.load()
    data = [
        v
        for y in range(edge, height - edge)
        for x in range(edge, width - edge)
        if not (x < 5 and y < 5 or x >= width - corner and y >= height - corner)
        for v in pixels[x, y]
    ]
    # PoE desaturates unaffordable rewards. Compare those to the same
    # luminance projection of the catalogue, keeping colour for the rest.
    gray = [
        (3 * r + 6 * g + b) // 10 for r, g, b in zip(data[::3], data[1::3], data[2::3])
    ]
    return tuple((v, math.sqrt(math.sumprod(v, v)) or 1) for v in (data, gray))


def similarity(icon, pattern, gray):
    framed = icon.framed or pattern.framed
    data, norm = icon.vector(framed)[gray]
    ref, length = pattern.vector(framed)[gray]
    return math.sumprod(data, ref) / (norm * length)


def confirmed_similarity(icon, pattern, gray):
    # A socket can cover the artwork on either side of the comparison.
    # Mask the same pixels on both sides to compare the visible artwork.
    sockets = set(icon.sockets + pattern.sockets)
    if not sockets:
        return similarity(icon, pattern, gray)
    framed = icon.framed or pattern.framed
    vectors = []
    for ref in (icon, pattern):
        small = ref.small.copy()
        draw = ImageDraw.Draw(small)
        for x, y in sockets:
            draw.ellipse((x - 8, y - 8, x + 7, y + 7), fill=0)
        vectors.append(vector(small, framed)[gray])
    (a, norm), (b, length) = vectors
    return math.sumprod(a, b) / (norm * length)


def library(rows):
    result = defaultdict(list)
    groups = defaultdict(list)
    for url, base, name, w, h, kind in rows:
        groups[url, w, h].append((base, name, kind))
    for (url, w, h), names in groups.items():
        try:
            im = Image.open(icon_path(url)).convert("RGBA")
        except OSError:
            continue
        bg = Image.new("RGB", im.size)
        bg.paste(im, (0, 0), im)
        result[w, h].append((Icon(bg, w, h), sorted(set(names))))
    return result


def stack(tile, tessdata):
    # Only count neutral white strokes. Bright coloured artwork can extend
    # behind the digits, especially on Omens.
    red, green, blue = tile.crop((2, 2, 43, 21)).split()
    white = ImageChops.darker(ImageChops.darker(red, green), blue)
    mask = white.point(lambda v: 255 if v >= 205 else 0)
    if not mask.crop((0, 0, 10, 18)).getbbox():
        return 1
    # White glints on an Omen can sit beside the stack count. A second
    # digit has substantially more ink than the diagonal glint.
    left = mask.crop((0, 0, 12, 19)).getbbox()
    if left[3] - left[1] < 5:
        # Dimmed stacks sometimes leave just one bright pixel of the digit.
        mask = white.point(lambda v: 255 if v >= 160 else 0)
        left = mask.crop((0, 0, 12, 19)).getbbox()
    right = mask.crop((12, 0, 24, 19)).histogram()[255]
    if (
        left[2] - left[0] <= 5
        and left[3] - left[1] >= 11
        and (right < 5 or right < 15 and deferred_frame(tile))
    ):
        return 1
    sample = ImageOps.expand(ImageOps.invert(mask).resize((205, 95)), 16, fill=255)
    data = io.BytesIO()
    sample.save(data, format="PNG")
    try:
        p = subprocess.run(
            [
                "tesseract",
                "stdin",
                "stdout",
                "--tessdata-dir",
                str(tessdata),
                "-l",
                "eng",
                "--psm",
                "7",
                "-c",
                "tessedit_char_whitelist=0123456789",
            ],
            input=data.getvalue(),
            capture_output=True,
            check=False,
            timeout=2,
            env=dict(os.environ, OMP_THREAD_LIMIT="1"),
        )
        value = p.stdout.strip()
        if value.isdigit() and 0 < int(value) <= 9999:
            return int(value)
    except (OSError, subprocess.TimeoutExpired):
        pass
    return 0


def box(x, y, w=1, h=1):
    return tuple(round(k * PITCH) for k in (x, y, x + w, y + h))


def crosses_divider(green, x, y, vertical):
    """Look for artwork interrupting the gold divider between two cells."""
    a, b, c, d = box(x, y)
    strip = (a - 3, b + 5, a + 3, d - 5) if vertical else (a + 5, b - 3, c - 5, b + 3)
    band = green.crop(strip)
    if not vertical:
        band = band.transpose(Image.Transpose.TRANSPOSE)
    # A bare divider has a bright center and dark edges. Item artwork
    # covers those pixels. Ignore corners, which may carry a defer marker.
    pixels = band.tobytes()
    covered = 0
    for i in range(0, len(pixels), 6):
        line = pixels[i : i + 6]
        low, high = min(line), max(line)
        if low > 21 or (high > 13 and high - low < 24):
            covered += 1
    return covered >= 7


def unknown_offers(im, cells, red_cells):
    """Group only unclaimed cells. Never extend a guess into a known item."""
    green = im.getchannel("G")
    remaining = set(cells)
    groups = []
    while remaining:
        start = remaining.pop()
        group = {start}
        queue = [start]
        while queue:
            x, y = queue.pop()
            for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                other = (nx, ny)
                if other not in remaining or (other in red_cells) != (
                    start in red_cells
                ):
                    continue
                if crosses_divider(green, max(x, nx), max(y, ny), nx != x):
                    remaining.remove(other)
                    group.add(other)
                    queue.append(other)
        groups.append(group)

    # A diagonal blade leaves the two corners of its rectangle blank.
    # Reclaim only isolated, occupied cells of the same tint, never a
    # neighbouring icon or a cell that belongs to another connected group.
    singles = {next(iter(group)) for group in groups if len(group) == 1}
    for group in groups:
        if len(group) == 1:
            continue
        xs, ys = zip(*group)
        w, h = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
        if w <= 2 and h <= 4 and len(group) * 3 >= w * h * 2:
            offer = Offer(min(xs), min(ys), w, h, source="unknown")
            missing = offer.cells - group
            if missing <= singles and all(
                (cell in red_cells) == (next(iter(group)) in red_cells)
                for cell in missing
            ):
                singles.difference_update(missing)
                yield offer
                continue
        for x, y in group:
            yield Offer(x, y, 1, 1, source="unknown")
    for x, y in singles:
        yield Offer(x, y, 1, 1, source="unknown")


def red_slot(pixels):
    red_bg = sum(48 <= r <= 72 and max(g, b) < 22 for r, g, b in pixels)
    blue_bg = sum(32 <= b <= 50 and max(r, g) < 22 for r, g, b in pixels)
    return red_bg >= 5 and red_bg > blue_bg


def tile_features(tile, w, h, red_background):
    red, green, blue = tile.split()
    # Only one channel carries the background tint. Test for
    # desaturation using the two untouched channels.
    if red_background:
        # Opaque equipment covers the red backing. Subtracting it from
        # leather and metal as well removes much of the item's colour.
        backing = ImageChops.darker(
            red.point(lambda n: 255 if 43 <= n <= 76 else 0),
            ImageChops.lighter(green, blue).point(lambda n: 255 if n < 20 else 0),
        )
        red = Image.composite(red.point(lambda n: max(0, n - 60)), red, backing)
        neutral = 2
    else:
        blue = blue.point(lambda n: max(0, n - 40))
        neutral = 0
    features = Icon(Image.merge("RGB", (red, green, blue)), w, h, deferred_frame(tile))
    rgb = features.vector(features.framed)[0][0]
    gray = sum(abs(u - v) for u, v in zip(rgb[neutral::3], rgb[1::3])) < 0.04 * sum(
        rgb[1::3]
    )
    return features, gray


def sample_features(tile, w, h):
    thumb = tile.crop((4, 4, 66, 66)).resize((12, 12))
    pixels = [thumb.getpixel((i % 12, i // 12)) for i in range(144)]
    return tile_features(tile, w, h, red_slot(pixels))


def copy_only_rows(rows):
    """Allow confirmed uniques missing from the public artwork catalogue."""
    try:
        groups = json.loads((CACHE / "trade-items.json").read_text())["result"]
    except (OSError, ValueError, KeyError):
        return
    sizes = {base: (w, h) for _, base, _, w, h, _ in rows}
    known = {(base, name) for _, base, name, _, _, _ in rows}
    for group in groups:
        for entry in group["entries"]:
            base, name = entry.get("type"), entry.get("name")
            if (
                name
                and base in sizes
                and (base, name) not in known
                and entry.get("flags", {}).get("unique")
            ):
                yield "", base, name, *sizes[base], "Unique"


def learned_icons(rows):
    learned = {}
    valid = {(base, name, group, w, h) for _, base, name, w, h, group in rows}
    for path in SAMPLES.glob("*.png"):
        try:
            with Image.open(path) as icon:
                base, name, group, w, h = json.loads(icon.info["item"])
                if (base, name, group, w, h) not in valid:
                    continue
                if abs(icon.width - w * PITCH) > 1 or abs(icon.height - h * PITCH) > 1:
                    continue
                features, gray = sample_features(icon.convert("RGB"), w, h)
                learned.setdefault((w, h), {})[path.stem] = (
                    (base, name, group),
                    features,
                    gray,
                )
        except (OSError, KeyError, ValueError, TypeError):
            log.warning("Skipping invalid Favours sample %s", path.name)
    return learned


def remember(learned, grid, offer):
    w, h = offer.w, offer.h
    tile = grid.crop(box(offer.x, offer.y, w, h))
    features, gray = sample_features(tile, w, h)
    meta = PngInfo()
    meta.add_text("item", json.dumps([*offer.item, w, h]))
    # Keep distinct appearances, but make copying an identical tile idempotent.
    digest = hashlib.sha256(
        json.dumps([*offer.item, w, h]).encode() + tile.tobytes()
    ).hexdigest()
    SAMPLES.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest = SAMPLES / (digest + ".png")
    tmp = dest.with_suffix(".tmp")
    tile.save(tmp, format="PNG", pnginfo=meta)
    tmp.replace(dest)
    learned.setdefault((w, h), {})[digest] = (offer.item, features, gray)


def scan(im, refs, tessdata, learned=None, *, read_counts=True):
    learned = learned or {}
    occupied = set()
    red_cells = set()
    for y in range(10):
        for x in range(12):
            a, b, c, d = box(x, y)
            tile = im.crop((a + 4, b + 4, c - 4, d - 4))
            if max(hi for lo, hi in tile.getextrema()) < 39:
                continue
            thumb = tile.resize((12, 12))
            pixels = [thumb.getpixel((i % 12, i // 12)) for i in range(144)]
            if (
                sum(
                    1
                    for r, g, b in pixels
                    if max(r, g, b) - min(r, g, b) > 13 or max(r, g, b) > 45
                )
                > 12
            ):
                occupied.add((x, y))
                if red_slot(pixels):
                    red_cells.add((x, y))
    offers = []
    sizes = refs.keys() | learned.keys()
    for x, y in sorted(occupied, key=lambda pos: (pos[1], pos[0])):
        if (x, y) not in occupied:
            continue
        candidates, confirmed = [], {}
        for w, h in sizes:
            if not all((x + i, y + j) in occupied for i in range(w) for j in range(h)):
                continue
            tile = im.crop(box(x, y, w, h))
            features, gray = tile_features(tile, w, h, (x, y) in red_cells)
            for item, pattern, is_gray in learned.get((w, h), {}).values():
                score = confirmed_similarity(features, pattern, gray or is_gray)
                key = (w, h, item)
                confirmed[key] = max(score, confirmed.get(key, 0))
            for pattern, names in refs.get((w, h), ()):
                score = similarity(features, pattern, gray)
                if score > 0.89:
                    candidates.append((score, w, h, names))
        best = max(confirmed.values(), default=0)
        # The same reward may have several confirmed appearances. Only
        # distinct identities or footprints compete for the winning margin.
        if best >= 0.97:
            candidates = [
                (score, w, h, [item]) for (w, h, item), score in confirmed.items()
            ]
        candidates.sort(reverse=True)
        if (
            not candidates
            or candidates[0][0] < 0.925
            or len(candidates) > 1
            and candidates[0][0] - candidates[1][0] < 0.014
        ):
            continue
        score, w, h, names = candidates[0]
        occupied.difference_update((x + i, y + j) for i in range(w) for j in range(h))
        log.debug("Favours %d,%d %.3f %s", x, y, score, names[:2])
        if len(names) != 1:
            offers.append(Offer(x, y, w, h, source="ambiguous"))
            continue
        offer = Offer(x, y, w, h, *names[0])
        if read_counts and (
            offer.group
            in (
                "StackableCurrency",
                "Omen",
                "MapFragment",
                "SoulCore",
                "PinnacleKeyStackable",
                "AtlasCurrency",
            )
            or offer.group.startswith("Uncut")
        ):
            offer.count = stack(im.crop(box(x, y, w, h)), tessdata)
        offers.append(offer)
    offers.extend(unknown_offers(im, occupied, red_cells))
    return sorted(offers, key=lambda o: (o.y, o.x))


@lru_cache
def inter_face(bold):
    style = "Bold" if bold else "Medium"
    try:
        match = subprocess.check_output(
            ["fc-match", "-f", "%{file}\n%{index}", f"Inter:style={style}"],
            text=True,
            timeout=2,
        )
        path, index = match.splitlines()
        return path, int(index)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), 0


@lru_cache(maxsize=64)
def font(size, face="regular"):
    if face == "game":
        fontin = Path(__file__).resolve().parents[1] / "app/data/Fontin-SmallCaps.ttf"
        if fontin.is_file():
            return ImageFont.truetype(str(fontin), size)
    path, index = inter_face(face == "bold")
    return ImageFont.truetype(path, size, index=index)


def amount(ex, divine=None):
    if ex > 200 and divine and divine > 0:
        number = f"{ex / divine:.2f}".rstrip("0").rstrip(".")
        return f"{number} div"
    rounded = math.floor(ex + 0.5)
    return f"{rounded} ex" if rounded else "<1 ex"


def mean_label(value, divine):
    if value is None:
        return "—"
    if value > 200 and divine:
        return amount(value, divine)
    if value < 0.01:
        return "<0.01 ex"
    return f"{value:.2f}".rstrip("0").rstrip(".") + " ex"


def render(
    offers, league, status="", divine=None, history=None, timing=None, notice=""
):
    im = Image.new("RGB", (1410, GRID[1]), KEY)
    draw = ImageDraw.Draw(im)

    def text(x, y, s, fill, size=16, face="regular", anchor="lm", width=1000):
        while size > 10 and font(size, face).getlength(s) > width:
            size -= 1
        face_font = font(size, face)
        if face_font.getlength(s) > width:
            while s and face_font.getlength(s + "…") > width:
                s = s[:-1]
            s += "…"
        draw.text((x, y), s, font=face_font, fill=fill, anchor=anchor)

    left, right = 945, 1408
    rows = min(15, len(offers))
    show_stats = bool(offers and not status and history is not None)
    extra = 27 if show_stats and timing else 0
    step = min(36, (492 - extra) // rows) if show_stats else 36
    bottom = 123 + rows * step + (85 if show_stats else 0) + extra
    draw.rectangle((left, 0, right, bottom), fill="#101316", outline="#897456", width=2)
    text(left + 17, 25, "Favours", GOLD, 28, "game")
    text(right - 16, 24, league, "#ddd3bc", 16, "regular", "rm", 285)
    if status or not offers:
        text(
            left + 17,
            57,
            status or "No rewards detected. Move the cursor away and press F4.",
            MUTED,
            15,
            width=422,
        )
        text(left + 17, 95, "F4  Rescan", GOLD, 14)
        return im
    text(left + 17, 54, "ITEM", MUTED, 13, "bold")
    text(right - 117, 54, "SOURCE", MUTED, 13, "bold", "rm")
    text(right - 16, 54, "VALUE", MUTED, 13, "bold", "rm")
    for index, offer in enumerate(offers):
        x, y, w, h = offer.x, offer.y, offer.w, offer.h
        a, _, c, d = box(x, y, w, h)
        source = offer.source
        color = (
            GREEN if source in ("exchange", "local") else GOLD if offer.price else MUTED
        )
        label = "…" if source in ("pending", "waiting") else "?"
        note = {
            "exchange": "Exchange",
            "local": "Local DB",
            "local_old": "Stale DB",
            "unknown": "Ctrl+C",
            "ambiguous": "Ctrl+C",
            "pending": "Checking",
            "error": "Unavailable",
            "waiting": "Retrying",
            "auth": "Check login",
            "empty": "No offers",
            "base": "Base",
            "trade": "Trade",
        }.get(source, source)
        if offer.price:
            label = amount(offer.price * (offer.count or 1), divine)
            if not offer.count:
                note = "Per unit"
                label += "/ea"
            elif offer.sellers:
                note += f" ({offer.sellers})"
        if offer.cached:
            if source != "local_old":
                note = "Cached" if source != "pending" else "Updating"
            color = "#b5cbdd"
        cx = (a + c) // 2
        width = min(
            c - a - 4, 94, max(50, math.ceil(font(19, "bold").getlength(label)) + 14)
        )
        draw.rounded_rectangle(
            (cx - width // 2, d - 27, cx + width // 2, d - 2),
            radius=4,
            fill="#101316",
            outline=color,
        )
        text(cx, d - 16, label, color, 19, "bold", "mm", width - 6)
        if index >= rows:
            continue
        row = 79 + index * step
        draw.line((left + 12, row - 14, right - 12, row - 14), fill="#313336")
        desc = offer.name or offer.base or f"Slot {x + 1}, {y + 1}"
        if offer.count > 1:
            desc = f"{offer.count}x {desc}"
        text(left + 17, row + 3, desc, "#f4eee1", 20, "game", "lm", 225)
        text(right - 117, row + 3, note, color, 15, "regular", "rm", 93)
        text(right - 16, row + 3, label, color, 19, "bold", "rm", 94)
    if show_stats:
        current = summarize(offers)
        top = bottom - 136 - extra
        draw.rectangle((left + 2, top, right - 2, top + 78 + extra), fill="#191e21")
        draw.line((left + 2, top, right - 2, top), fill="#897456")
        for x, title in [
            (left + 17, "SELECTION"),
            (left + 195, "PRICED"),
            (left + 313, "AVG / ITEM"),
            (right - 16, "AVG / ROLL"),
        ]:
            text(
                x, top + 15, title, MUTED, 12, "bold", "lm" if x == left + 17 else "rm"
            )
        for y, title, stats in (
            (top + 38, "This roll", current),
            (top + 63, f"History ({history.rolls:,})", history),
        ):
            text(left + 17, y, title, "#e8decb", 15, "regular", "lm", 112)
            text(
                left + 195,
                y,
                f"{stats.priced}/{stats.items}",
                MUTED,
                14,
                "regular",
                "rm",
                76,
            )
            text(
                left + 313,
                y,
                mean_label(stats.average, divine),
                GOLD,
                18,
                "bold",
                "rm",
                111,
            )
            text(
                right - 16,
                y,
                mean_label(stats.per_roll, divine),
                "#f4eee1",
                16,
                "bold",
                "rm",
                110,
            )
        if timing:
            elapsed, average, scans, outcome = timing
            draw.line((left + 13, top + 78, right - 13, top + 78), fill="#343b40")
            caption = {
                "complete": "Scan",
                "failed": "Scan failed",
                "running": "Scanning",
            }.get(outcome, "Scan")
            text(left + 17, top + 92, caption, MUTED, 14)
            text(
                left + 195,
                top + 92,
                f"{elapsed:.1f} s",
                GREEN if outcome == "complete" else GOLD,
                15,
                "bold",
                "rm",
                85,
            )
            text(left + 213, top + 92, f"Avg ({scans:,})", MUTED, 14, width=115)
            text(
                right - 16,
                top + 92,
                f"{average:.1f} s" if average is not None else "—",
                "#f4eee1",
                15,
                "bold",
                "rm",
                89,
            )
    text(
        left + 17,
        bottom - 38,
        "poe.ninja · Local prices"
        if any(o.source in ("local", "local_old") for o in offers)
        else "Trade median excludes item rolls",
        MUTED,
        14,
    )
    text(
        left + 17,
        bottom - 16,
        notice or "F4  Rescan     Ctrl+C  Identify     Ctrl+D  Inspect",
        GOLD,
        14,
        width=385,
    )
    if divine:
        text(
            right - 16,
            bottom - 38,
            f"1 div = {divine:.1f} ex",
            MUTED,
            14,
            "regular",
            "rm",
            175,
        )
    if len(offers) > rows:
        text(
            right - 15,
            bottom - 16,
            f"+{len(offers) - rows}",
            MUTED,
            14,
            "regular",
            "rm",
        )
    return im


def identify(offers, rows, text):
    """Refine one slot from a manually copied PoE item. Only look up known names."""
    try:
        pos, rarity, title, line, quantity = text.splitlines()[:5]
        x, y = map(int, pos.split())
    except ValueError:
        return
    if not (0 <= x < 12 and 0 <= y < 10):
        return
    matches = []
    for _, base, name, w, h, group in rows:
        if name:
            if rarity == "Unique" and title == name and line == base:
                matches.append((base, name, w, h, group))
        elif rarity != "Unique" and (
            base in (line, title) or rarity == "Magic" and f" {base} " in f" {title} "
        ):
            matches.append((base, name, w, h, group))
    if not matches or not quantity.isdigit() or not 1 <= int(quantity) <= 9999:
        return
    base, name, w, h, group = max(matches, key=lambda row: len(row[0]))
    # The cursor may be anywhere on a multi-cell item. Only accept an
    # unambiguous placement fully inside occupied cells. In particular,
    # a neighbouring ambiguous reward is not free space.
    occupied = {cell: o for o in offers for cell in o.cells}
    old = occupied.get((x, y))
    if old is None:
        return
    placements = []
    for left in range(max(0, x - w + 1), min(12 - w, x) + 1):
        for top in range(max(0, y - h + 1), min(10 - h, y) + 1):
            candidate = Offer(left, top, w, h, base, name, group, int(quantity))
            area = candidate.cells
            if not old.cells <= area or not area <= occupied.keys():
                continue
            if all(
                occupied[cell] is old
                or (occupied[cell].source == "unknown" and occupied[cell].cells <= area)
                for cell in area
            ):
                placements.append(candidate)
    if len(placements) != 1:
        return
    identified = placements[0]
    area = identified.cells
    offers[:] = [o for o in offers if o.cells.isdisjoint(area)]
    offers.append(identified)
    offers.sort(key=lambda o: (o.y, o.x))
    return identified


def confirm_copy(offers, rows, text, learned, grid, refs):
    identified = identify(offers, rows, text)
    if not identified:
        return "Item or slot unclear. Press F4 and copy again."
    try:
        remember(learned, grid, identified)
    except OSError:
        log.exception("Unable to save confirmed icon")
        return "Identified, but could not save the icon."
    # Replay the original grid with the on-disk samples. This checks that
    # the next scan can recover the whole item without the cursor or clipboard.
    saved = learned_icons(rows)
    learned.clear()
    learned.update(saved)
    replay = scan(grid, refs, None, saved, read_counts=False)
    label = identified.name or identified.base
    if any(o.cells == identified.cells and o.item == identified.item for o in replay):
        return "Saved and verified: " + label
    log.warning("Favours icon still ambiguous after copy: %s", label)
    return "Saved, but image is ambiguous: " + label


def publish(frame, offers, market, status="", history=None, timing=None, notice=""):
    if not frame.exists():
        return
    tmp = frame.with_suffix(".tmp")
    render(
        offers,
        market.league,
        status,
        market.rates.get("divine"),
        history,
        timing,
        notice,
    ).save(tmp, format="BMP")
    tmp.replace(frame.with_suffix(".bmp"))


class ScanTimer:
    def __init__(self, history, league):
        self.started = time.monotonic()
        self.utc = datetime.now(UTC).isoformat(timespec="milliseconds")
        self.outcome = "running"
        self.elapsed = None
        self.history, self.league = history, league
        self.average, self.scans = history.scan_times(league)

    def finish(self, outcome, roll=None, offers=()):
        if self.elapsed is not None:
            return
        self.elapsed = time.monotonic() - self.started
        self.outcome = outcome
        entry = (
            roll,
            self.utc,
            self.elapsed,
            outcome,
            len(offers),
            summarize(offers).priced,
        )
        self.average, self.scans = self.history.scan_times(self.league, entry)

    def values(self):
        elapsed = (
            self.elapsed
            if self.elapsed is not None
            else time.monotonic() - self.started
        )
        return elapsed, self.average, self.scans, self.outcome


WORKERS = 2


class PriceUpdates:
    """Workers return quotes. Only the UI thread updates offers and history."""

    def __init__(self, frame, offers, market, pool, history=None, timer=None):
        self.history = history
        self.roll = None
        self.frame, self.offers = frame, offers
        self.market, self.pool = market, pool
        self.local = Market(market.league, None)
        self.jobs = {}
        self.next_check = 0
        self.timer = timer
        self.notice = ""
        self.stats = None
        self.preview()

    def cancel(self, outcome="cancelled"):
        for job in self.jobs.values():
            job.cancel()
        if self.timer:
            self.timer.finish(outcome, self.roll, self.offers)

    def draw(self, changed=True):
        if not self.frame.exists():
            return
        if changed and self.history:
            self.roll, self.stats = self.history.record(
                self.roll, self.local.league, self.offers, self.local.rates
            )
        self.redraw_at = time.monotonic() + 0.5
        publish(
            self.frame,
            self.offers,
            self.local,
            notice=self.notice,
            history=self.stats,
            timing=self.timer.values() if self.timer else None,
        )

    def preview(self, reprice=False):
        if reprice:
            self.local = Market(self.market.league, None)
        for offer in self.offers:
            if not offer.base or (
                not reprice and (offer.price or offer.source != "pending")
            ):
                continue
            if (
                reprice
                and offer.source in ("local", "local_old")
                and self.local.book.lookup(offer.base, offer.name) is None
            ):
                offer.source = "pending"
                offer.cached = True
            try:
                price, source, sellers = self.local.quote(*offer.item)
            except (ValueError, KeyError, OSError, TypeError, RuntimeError):
                continue
            if price:
                offer.price = price
                if source in ("local", "local_old"):
                    offer.source = offer.quote_source = source
                    offer.sellers = 0
                    offer.cached = source == "local_old"
                    offer.retry_at = 0
                elif offer.source in ("pending", "waiting", "error", "auth"):
                    offer.cached = True
                    offer.quote_source, offer.sellers = source, sellers
                else:
                    offer.source, offer.sellers = source, sellers
        self.draw()

    def receive(self, item, future):
        if item is None:
            try:
                future.result()
            except (ValueError, KeyError, OSError, TypeError):
                log.warning("Unable to update exchange rates")
            else:
                self.preview(reprice=True)
            self.next_check = time.time() + min(30, RATE_TTL)
            return
        matches = [o for o in self.offers if o.item == item]
        retry_at = 0
        value, source, sellers = None, "error", 0
        try:
            value, source, sellers = future.result()
            if not value:
                source = "empty"
        except TradeWait as exc:
            if matches and matches[0].retries < 2:
                retry_at = max(time.time() + 1, exc.until)
                source = "waiting"
        except TradeError as exc:
            log.warning("Quote unavailable for %s (%s)", item, exc)
            if exc.status in (401, 403):
                source = "auth"
        except (OSError, ValueError, KeyError, RuntimeError, TypeError) as exc:
            log.warning("Quote unavailable for %s (%s)", item, type(exc).__name__)
        for offer in matches:
            if value or source == "empty":
                offer.price = value
                offer.cached = False
            offer.source = source
            if value and source == "local_old":
                offer.cached = True
                offer.quote_source = source
            if not offer.cached:
                offer.sellers = sellers
            offer.retry_at = retry_at
            if retry_at:
                offer.retries += 1

    def step(self):
        if not self.frame.exists():
            return
        if self.notice and time.monotonic() >= self.notice_until:
            self.notice = ""
            self.draw(False)
        changed = False
        for item, future in list(self.jobs.items()):
            if future.done():
                del self.jobs[item]
                self.receive(item, future)
                changed = True
        now = time.time()
        if not self.jobs and now >= self.next_check:
            if self.market.rates_due():
                self.jobs[None] = self.pool.submit(self.market.refresh_rates)
            self.next_check = now + min(30, RATE_TTL)
        if None not in self.jobs:
            waiting = [
                o
                for o in self.offers
                if o.source == "pending" or (o.retry_at and o.retry_at <= now)
            ]
            for o in sorted(
                waiting,
                key=lambda o: (
                    o.group not in ("Omen", "StackableCurrency", "MapFragment")
                ),
            ):
                if len(self.jobs) >= WORKERS or not self.frame.exists():
                    break
                if o.item not in self.jobs:
                    self.jobs[o.item] = self.pool.submit(self.market.quote, *o.item)
        running = self.timer and self.timer.elapsed is None
        if running and not self.jobs and not any(o.retry_at for o in self.offers):
            outcome = "complete"
            if not self.offers:
                outcome = "empty"
            elif not any(o.base for o in self.offers) or any(
                o.source in ("auth", "error", "waiting") for o in self.offers
            ):
                outcome = "failed"
            self.timer.finish(outcome, self.roll, self.offers)
            changed = True
        if changed or (running and time.monotonic() >= self.redraw_at):
            self.draw(changed)


def serve(spool, tessdata, trade):
    history = History(SAMPLES.parent / "favours-history.sqlite3")
    try:
        with ThreadPoolExecutor(
            max_workers=WORKERS, thread_name_prefix="favours"
        ) as pool:
            run_session(spool, tessdata, trade, pool, history)
    finally:
        history.close()


def run_session(spool, tessdata, trade, pool, history):
    folder = spool / "favours"
    folder.mkdir(mode=0o700, exist_ok=True)
    rows = refs = current = updates = grid = None
    while spool.is_dir():
        time.sleep(0.12)
        frame = next(folder.glob("*.scan"), None)
        if frame != current:
            if updates:
                updates.cancel()
            updates = grid = None
        if not frame:
            current = None
            continue
        png = frame.with_suffix(".png")
        try:
            if frame != current:
                current = frame
                market = timer = None
                league = (
                    frame.read_text(encoding="utf-8-sig").strip().replace("%20", " ")
                )
                timer = ScanTimer(history, league)
                market = Market(league, trade, frame)
                publish(frame, [], market, "Scanning rewards…")
                with Image.open(png) as bitmap:
                    grid = bitmap.convert("RGB")
                png.unlink(missing_ok=True)
                if refs is None:
                    rows = catalogue(trade)
                    if not any(icon_path(r[0]).exists() for r in rows):
                        publish(
                            frame,
                            [],
                            market,
                            "Downloading item icons for the first scan…",
                        )
                        warm(rows)
                    refs = library(rows)
                    rows.extend(copy_only_rows(rows))
                    learned = learned_icons(rows)
                offers = scan(grid, refs, tessdata, learned)
                if not frame.exists():
                    timer.finish("cancelled", offers=offers)
                    continue
                updates = PriceUpdates(frame, offers, market, pool, history, timer)
            if updates is None:
                continue
            for item in sorted(folder.glob(frame.stem + "-*.item")):
                try:
                    copy = item.read_text(encoding="utf-8-sig")
                except FileNotFoundError:
                    continue
                item.unlink(missing_ok=True)
                if frame.exists():
                    updates.notice = confirm_copy(
                        offers, rows, copy, learned, grid, refs
                    )
                    updates.notice_until = time.monotonic() + 5
                    updates.preview()
            updates.step()
        except Exception:
            outcome = "failed" if frame.exists() else "cancelled"
            if updates:
                updates.cancel(outcome)
            elif timer:
                timer.finish(outcome)
            if not frame.exists():
                continue
            log.exception("Unable to process Favours frame")
            updates = None
            if market:
                publish(frame, [], market, "Scan failed. Press F4 to retry.")
            png.unlink(missing_ok=True)

    if updates:
        updates.cancel()


if __name__ == "__main__":
    if os.getenv("FAVOURS_TRADE_TRACE") == "1":
        logging.basicConfig(level=logging.INFO)
    bridge = Trade()
    try:
        if sys.argv[1:] == ["--warm"]:
            warm(catalogue(bridge))
        else:
            serve(Path(sys.argv[1]), Path(sys.argv[2]), bridge)
    finally:
        bridge.close()
