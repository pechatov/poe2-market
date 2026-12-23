import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

import favours as ui

ROWS = [("", "Gothic Quarterstaff", "The Sentry", 2, 4, "Unique")]
COPY = "3 7\nUnique\nThe Sentry\nGothic Quarterstaff\n1"


def grid(x=2, y=4, socket=False, gray=False):
    image = Image.new("RGB", ui.GRID)
    a, b, c, d = ui.box(x, y, 2, 4)
    tile = Image.new("RGB", (c - a, d - b), (4, 4, 44))
    pen = ImageDraw.Draw(tile)
    pen.line((48, 270, 90, 15), fill=(85, 85, 125), width=8)
    color = (130, 130, 170) if gray else (190, 125, 100)
    pen.ellipse((72, 5, 105, 38), fill=color)
    pen.ellipse((38, 248, 65, 277), fill=color)
    if socket:
        pen.ellipse((44, 114, 96, 166), fill=(145, 130, 110))
        pen.ellipse((51, 121, 89, 159), fill=(15, 14, 12))
    image.paste(tile, (a, b))
    return image


def slots():
    return [ui.Offer(x, y, 1, 1, source="unknown") for y in range(4, 8) for x in (2, 3)]


class LearningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        samples = patch.object(ui, "SAMPLES", Path(tmp.name))
        samples.start()
        self.addCleanup(samples.stop)

    def test_copy_from_last_slot_then_move_and_remove_socket(self):
        learned = {}
        offers = slots()
        image = grid(socket=True)
        raw, _ = ui.sample_features(image.crop(ui.box(2, 4, 2, 4)), 2, 4)
        clean, _ = ui.sample_features(grid().crop(ui.box(2, 4, 2, 4)), 2, 4)
        self.assertLess(ui.similarity(raw, clean, False), 0.97)
        self.assertIn((18, 36), raw.sockets)
        notice = ui.confirm_copy(offers, ROWS, COPY, learned, image, {})
        self.assertIn("Saved and verified", notice)
        self.assertEqual(len(offers), 1)
        for bank in (learned, ui.learned_icons(ROWS)):
            found = ui.scan(grid(0, 0), {}, None, bank)
            self.assertEqual(
                [(o.x, o.y, o.w, o.h, o.name) for o in found],
                [(0, 0, 2, 4, "The Sentry")],
            )

    def test_variants_do_not_overwrite_or_compete(self):
        for image in (grid(), grid(), grid(socket=True)):
            ui.confirm_copy(slots(), ROWS, COPY, {}, image, {})
        self.assertEqual(len(list(ui.SAMPLES.glob("*.png"))), 2)
        bank = ui.learned_icons(ROWS)
        self.assertEqual(len(bank[2, 4]), 2)
        self.assertEqual(ui.scan(grid(gray=True), {}, None, bank)[0].name, "The Sentry")

    def test_same_pixels_different_items_stay_ambiguous(self):
        rows = ROWS + [("", "Gothic Quarterstaff", "Other", 2, 4, "Unique")]
        bank = {}
        ui.confirm_copy(slots(), rows, COPY, bank, grid(), {})
        with self.assertLogs("favours", level="WARNING"):
            result = ui.confirm_copy(
                slots(), rows, COPY.replace("The Sentry", "Other"), bank, grid(), {}
            )
        self.assertIn("ambiguous", result)
        self.assertFalse(any(o.base for o in ui.scan(grid(), {}, None, bank)))

    def test_invalid_copy_or_save_error_never_reports_success(self):
        offers = slots()
        self.assertIn(
            "unclear", ui.confirm_copy(offers, ROWS, "invalid", {}, grid(), {})
        )
        self.assertEqual(len(offers), 8)
        with (
            patch.object(ui, "remember", side_effect=OSError),
            self.assertLogs("favours"),
        ):
            result = ui.confirm_copy(offers, ROWS, COPY, {}, grid(), {})
        self.assertIn("could not save", result)
        self.assertEqual(offers[0].name, "The Sentry")
        self.assertFalse(ui.learned_icons(ROWS))
