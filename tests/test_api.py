import json
import unittest
from unittest.mock import patch

import poe2_market
from poe2_market import inventory, inventory_market
from test_inventory import gear


class ApiTests(unittest.TestCase):
    def test_offline_profile_and_serialization(self):
        with patch.object(inventory, "CUSTOM", inventory.ROOT), \
             patch.object(inventory_market, "comparable", side_effect=AssertionError), \
             patch.object(inventory_market, "economy", side_effect=AssertionError):
            text = gear("Sceptres", (1, "+4 to Level of all Minion Skills"),
                        (1, "60% increased Spirit"))
            result = poe2_market.evaluate(text, use_market=False)
            self.assertEqual(result, json.loads(json.dumps(result)))
            self.assertIn(result["color"], ("green", "purple"))
            self.assertGreaterEqual(result["divine_range"][0], 3)
            unknown = poe2_market.evaluate(gear("Rings"), use_market=False)
            self.assertIsNone(unknown["divine_range"])

    def test_divine_ranges(self):
        self.assertEqual(inventory_market.BANDS, {
            "red": (0, 1), "yellow": (1, 3), "green": (3, 10), "purple": (10, None)
        })
