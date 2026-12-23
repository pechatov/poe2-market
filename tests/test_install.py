import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import install


class RestoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "data"
        self.launcher = self.root / "bin/poe2-exile-ui"
        self.stage = self.root / "stage"
        self.stage.mkdir()
        self.enterContext(patch.object(install, "DATA", self.data))
        self.enterContext(patch.object(install, "LAUNCHER", self.launcher))

    def test_presets_and_upgrade(self):
        app = self.data / "app"
        default = app / "data/english/[leveltracker] default guide 2.json"
        default.parent.mkdir(parents=True)
        default.write_text(json.dumps([[["step"]] for _ in range(7)]))
        install.presets(app)
        self.assertIn("act7=", (app / "ini 2/leveling guide.ini").read_text("utf-16"))
        self.assertIn("limit 3 cur=3", (app / "ini 2/stash-ninja.ini").read_text("utf-16"))
        hotkeys = Path("ini 2/hotkeys.ini")
        install.write_ini(app / hotkeys, "[hotkeys]\nomni-hotkey=F9\n")
        (app / "exports").mkdir()
        (app / "exports/custom.txt").write_text("keep")
        (app / "obsolete.ahk").touch()
        (self.stage / "data").mkdir()
        install.preserve(app, self.stage)
        install.presets(self.stage)
        self.assertEqual((app / hotkeys).read_bytes(), (self.stage / hotkeys).read_bytes())
        self.assertTrue((self.stage / "exports/custom.txt").exists())
        self.assertFalse((self.stage / "obsolete.ahk").exists())

    def test_price_endpoint_survives_two_updates(self):
        self.data.mkdir()
        url = "http://127.0.0.2:30126/v1/prices"
        old = self.data / "favours_prices.py"
        old.write_text(f'URL = os.environ.get("POE_PRICES_URL", "{url}")')
        install.migrate_prices(self.data, self.stage)
        old.unlink()
        install.migrate_prices(self.stage, self.data)
        self.assertEqual((self.data / "prices.url").read_text().strip(), url)

    def test_refuse_running_game(self):
        with patch("install.subprocess.run", return_value=subprocess.CompletedProcess([], 0)):
            with self.assertRaises(SystemExit):
                install.activate(self.stage)
        self.assertFalse(self.data.exists())

    def test_rollback_when_launcher_cannot_be_installed(self):
        self.data.mkdir()
        self.launcher.parent.mkdir()
        self.launcher.write_text("old")
        (self.data / "app").mkdir()
        (self.data / "app/original").touch()
        (self.stage / "app").mkdir()
        (self.stage / "integration").mkdir()
        with patch("install.ensure_closed"), patch.object(Path, "replace", side_effect=OSError):
            with self.assertRaises(OSError):
                install.activate(self.stage)
        self.assertTrue((self.data / "app/original").exists())
        self.assertFalse((self.data / "integration").exists())
        self.assertEqual(self.launcher.read_text(), "old")
