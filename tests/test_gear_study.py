from pathlib import Path
import tempfile
import unittest

from tools import gear_study as study


class StudyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_eligible_tiers_and_ranges(self):
        path = self.root / "mods"
        path.write_text(''.join(
            f'["Life{i}_"] = {{ type = "Prefix", affix = "Test", "+({i}0-{i}9) to maximum Life", '
            f'statOrder = {{}}, level = {i}, group = "Life", weightKey = {{"ring","default"}}, '
            f'weightVal = {{{int(i != 3)},1}} }}\n' for i in range(1, 4)))
        base = {"tags": ["ring", "default"]}
        data = study.catalog(path)
        self.assertEqual(study.tier_for("Life1_", base, data), 2)
        self.assertIsNone(study.tier_for("Life3_", base, data))
        text = "Implicits: 1\n+12 to maximum Life\n+23 to maximum Life\n{rune}+12 to maximum Life"
        self.assertEqual(list(study.infer_mods(text, base, data)), [("Prefix", "Life2_")])

    def test_active_equipment_only(self):
        path = self.root / "equipment.xml"
        path.write_text("""<Build><Items activeItemSet="2" weaponSet="2">
            <Item id="1">Bow</Item><Item id="2">Staff</Item><Item id="3">Ring</Item>
            <ItemSet id="1"><Slot name="Weapon 1 Swap" itemId="1"/></ItemSet>
            <ItemSet id="2"><Slot name="Weapon 1" itemId="1"/><Slot name="Weapon 1 Swap" itemId="2"/>
            <Slot name="Ring 1" itemId="3"/><Slot name="Flask 1" itemId="4"/></ItemSet>
            </Items></Build>""")
        self.assertEqual(list(study.equipment(path)), [("Weapon 1", "Staff"), ("Ring 1", "Ring")])

    def test_normal_quality_prefixes(self):
        raw = "Rarity: NORMAL\nExceptional Runeforged Glorious Plate"
        bases = {"Glorious Plate": {"item_class": "Body Armour"}}
        self.assertEqual(study.parse_item(raw, bases, None)["kind"], "body armours")
