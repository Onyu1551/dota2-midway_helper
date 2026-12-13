import json
import os
import tempfile
import unittest
from unittest import mock

from midway import gsi, paths

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "gsi_sample.json")


class GSIParseTest(unittest.TestCase):
    def setUp(self):
        with open(FIXTURE, encoding="utf-8") as f:
            self.payload = json.load(f)

    def test_parse_sample(self):
        st = gsi.parse(self.payload)
        self.assertEqual(st["hero_name"], "npc_dota_hero_legion_commander")
        self.assertEqual(st["hero_level"], 11)
        self.assertEqual(st["gold"], 2350)
        locs = {i["name"]: i["loc"] for i in st["items"]}
        self.assertEqual(locs["item_sange"], "inventory")
        self.assertEqual(locs["item_dark_carnival_affix_item_stat_bonus"], "backpack")
        self.assertEqual(locs["item_mask_of_madness"], "stash")
        self.assertEqual(locs["item_tpscroll"], "teleport")
        self.assertEqual(locs["item_dark_carnival_relic_tether"], "neutral")
        self.assertNotIn("empty", locs)
        self.assertEqual([a["name"] for a in st["abilities"]][0], "legion_commander_overwhelming_odds_dc")
        self.assertEqual(st["map"]["customgamename"], "dark_carnival")

    def test_gold_fallback_and_missing_sections(self):
        st = gsi.parse({"player": {"gold_reliable": 100, "gold_unreliable": 50}})
        self.assertEqual(st["gold"], 150)
        self.assertIsNone(st["hero_name"])
        self.assertEqual(st["items"], [])

    def test_spectator_like_nested_hero_is_ignored(self):
        st = gsi.parse({"hero": {"team2": {"player0": {"name": "npc_dota_hero_axe"}}}})
        self.assertIsNone(st["hero_name"])


class GSIConfigTest(unittest.TestCase):
    def test_install_cfg_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "game", "dota"))
            path, changed = gsi.install_cfg(3010, "tok123", d)
            self.assertTrue(changed)
            with open(path, encoding="utf-8") as f:
                text = f.read()
            self.assertIn('"uri"\t\t"http://127.0.0.1:3010/gsi"', text)
            self.assertIn('"token"\t"tok123"', text)
            self.assertEqual(gsi.install_cfg(3010, "tok123", d), (path, False))
            self.assertTrue(gsi.install_cfg(3011, "tok123", d)[1])

    def test_launch_options(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "12345", "config", "localconfig.vdf")
            os.makedirs(os.path.dirname(p))
            with open(p, "w", encoding="utf-8") as f:
                f.write('"UserLocalConfigStore"{"Software"{"Valve"{"Steam"{"apps"{"570"{'
                        '"LaunchOptions" "-novid -gamestateintegration"}}}}}}')
            with mock.patch.object(paths, "steam_localconfigs", return_value=[p]):
                res = gsi.launch_options()
            self.assertEqual(res, [{"account": "12345", "options": "-novid -gamestateintegration", "has_flag": True}])


if __name__ == "__main__":
    unittest.main()
