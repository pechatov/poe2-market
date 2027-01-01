import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from poe2_market import inventory as inv
from tools import affix_tiers as editor


class AffixEditorTests(unittest.TestCase):
    def setUp(self):
        with patch.object(inv, "CUSTOM", inv.ROOT):
            self.profile = inv.rules()

    def test_offline_editor_tracks_rules_without_personal_history(self):
        html = editor.EDITOR.read_text(encoding="utf-8")
        self.assertEqual(editor.render(self.profile), html)
        self.assertIn('<script id="history" type="application/json">null</script>', html)
        data = editor.catalogue(self.profile)
        self.assertEqual(set(data["kinds"]), inv.CRAFTABLE)
        tiers = {row[0]: row[-1] for row in data["rows"]}
        self.assertEqual(tiers["movement"], "SSABC")
        self.assertEqual(tiers["def_flat"], "AABBC")
        self.assertEqual(tiers["life"], "SAABC")
        self.assertEqual(tiers["requirements"], "CCCCC")
        self.assertFalse({"atlas", "charges", "relic"} & tiers.keys())

    def test_personal_copy_deduplicates_and_only_embeds_craftable_item_facts(self):
        text = """Item Class: Boots
Rarity: Rare
Test </script>
Dragonscale Boots
--------
Item Level: 82
--------
{ Prefix Modifier "Test" (Tier: 1) }
35% increased Movement Speed
{ Suffix Modifier "Other" (Tier: 2) }
+40% to Fire Resistance"""
        magic = text.replace("Rare\nTest </script>", "Magic").replace(
            "+40% to Fire Resistance", "35% reduced Attribute Requirements")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "inventory.sqlite3"
            with closing(inv.history(path)) as db:
                for raw in [text, text, magic, text + "\n--------\nCorrupted",
                            text.replace("82", "79"), text.replace("Movement Speed", "Unknown")]:
                    result = inv.evaluate(raw, self.profile, use_market=False)
                    inv.record(db, raw, result, {"private_position": 23})
            html = editor.render(self.profile, path)
        payload = html.split('<script id="history" type="application/json">')[1].split('</script>')[0]
        self.assertNotIn("private_position", html)
        self.assertNotIn("Test </script>", html)
        self.assertEqual(json.loads(payload), [
            ["boots", "Dragonscale Boots", "", 82, [["movement", 1, "p"], ["requirements", 2, "s"]], False],
            ["boots", "Dragonscale Boots", "Test </script>", 82, [["movement", 1, "p"], ["res", 2, "s"]], True],
        ])
