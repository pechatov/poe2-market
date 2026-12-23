import unittest
from unittest.mock import patch

from PIL import Image, ImageChops, ImageDraw

import favours as ui


def reward(w=1, h=1, gray=False):
    art = Image.new("RGB", (round(w * ui.PITCH), round(h * ui.PITCH)))
    draw = ImageDraw.Draw(art)
    color = (98, 98, 98) if gray else (180, 110, 30)
    draw.line((13, art.height - 16, art.width - 11, 12), fill=color, width=9)
    draw.ellipse((22, 16, 38, 42), fill=color)
    return art


def in_grid(art, framed=True, gray=False):
    tile = Image.new("RGB", art.size, (0, 0, 40))
    tile = ImageChops.add(tile, art)
    if framed:
        w, h = tile.size
        draw = ImageDraw.Draw(tile)
        rim = (110, 110, 110) if gray else (245, 190, 55)
        draw.rectangle((3, 3, w - 4, h - 4), outline=rim, width=3)
        draw.ellipse((w - 25, h - 26, w - 5, h - 4), outline=rim, width=3)
    return tile


class DeferredTests(unittest.TestCase):
    def test_framed_and_unframed_rewards(self):
        for w, h, gray in [(1, 1, False), (1, 1, True), (2, 3, False)]:
            with self.subTest(size=(w, h), gray=gray):
                art = reward(w, h, gray)
                grid = Image.new("RGB", ui.GRID)
                grid.paste(in_grid(art, gray=gray))
                grid.paste(in_grid(art, framed=False), (ui.box(w, 0)[0], 0))
                refs = {(w, h): [(ui.Icon(art, w, h), [("Reward", "", "Unique")])]}
                offers = ui.scan(grid, refs, None)
                self.assertEqual(
                    [(o.x, o.y, o.w, o.h, o.base) for o in offers],
                    [(0, 0, w, h, "Reward"), (w, 0, w, h, "Reward")],
                )

    def test_framed_sample_matches_plain_item(self):
        art = reward()
        sample, gray = ui.sample_features(in_grid(art), 1, 1)
        plain, _ = ui.sample_features(in_grid(art, framed=False), 1, 1)
        self.assertTrue(sample.framed)
        self.assertFalse(plain.framed)
        self.assertGreater(ui.similarity(plain, sample, gray), 0.985)

    def test_opaque_boots_on_red_backing(self):
        for color in [(92, 65, 30), (65, 65, 65)]:
            with self.subTest(color=color):
                art = Image.new("RGB", (141, 140))
                draw = ImageDraw.Draw(art)
                draw.polygon([(20, 10), (60, 19), (47, 104), (14, 131)], fill=color)
                draw.polygon([(67, 15), (99, 10), (128, 130), (84, 116)], fill=color)
                tile = Image.new("RGB", art.size, (61, 4, 4))
                tile.paste(art, mask=art.getchannel("G").point(lambda v: 255 if v else 0))
                grid = Image.new("RGB", ui.GRID)
                grid.paste(tile, (70, 562))
                refs = {(2, 2): [(ui.Icon(art, 2, 2), [("Boots", "Pair", "Unique")])]}
                offers = ui.scan(grid, refs, None)
                self.assertEqual(
                    [(o.x, o.y, o.w, o.h, o.name) for o in offers],
                    [(1, 8, 2, 2, "Pair")],
                )

    @patch("favours.subprocess.run")
    def test_dimmed_single_stack(self, run):
        tile = in_grid(reward(gray=True), framed=False)
        draw = ImageDraw.Draw(tile)
        draw.rectangle((10, 7, 11, 18), fill=(176, 176, 176))
        draw.point((10, 16), fill="white")
        self.assertEqual(ui.stack(tile, "."), 1)
        run.assert_not_called()

    @patch("favours.subprocess.run")
    def test_glint_beside_one_and_actual_second_digit(self, run):
        tile = in_grid(reward())
        draw = ImageDraw.Draw(tile)
        draw.rectangle((10, 7, 11, 18), fill="white")
        draw.line((15, 7, 25, 17), fill="white")
        self.assertEqual(ui.stack(tile, "."), 1)
        run.assert_not_called()
        draw.rectangle((19, 7, 20, 18), fill="white")
        run.return_value.stdout = b"11"
        self.assertEqual(ui.stack(tile, "."), 11)
        run.assert_called_once()
