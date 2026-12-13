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
            self.assertEqual(res, [{"account": "12345", "options": "-novid -gamestateintegration", "has_flag": True,
                                    "flag": {"ok": True, "problem": None, "found": "-gamestateintegration"}}])

    def write_cfg(self, d, account, options):
        p = os.path.join(d, account, "config", "localconfig.vdf")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            # 老版本 Steam 的键名是 Apps（大写），也要能读
            f.write('"UserLocalConfigStore"{"Software"{"Valve"{"Steam"{"Apps"{"570"{'
                    '"LaunchOptions" "' + options + '"}}}}}}')
        return p

    def test_launch_options_extra_paths_cache_and_typo(self):
        with tempfile.TemporaryDirectory() as d:
            a = self.write_cfg(d, "111", "-novid")
            b = self.write_cfg(os.path.join(d, "other_steam"), "222", "-gamestateintergration")
            with mock.patch.object(paths, "steam_localconfigs", return_value=[a]):
                res = gsi.launch_options([b, a])  # 重复的路径只读一次
                self.assertEqual([(x["account"], x["has_flag"], x["flag"]["problem"]) for x in res],
                                 [("111", False, "missing"), ("222", False, "typo")])
                hints = gsi.launch_hints(res)
                self.assertEqual(len(hints), 1)  # 写错的给出具体问题，不再加「没找到」那条
                self.assertIn("Steam 账号 222", hints[0])
                self.assertIn("「-gamestateintergration」，拼写不对", hints[0])
                # 文件改了以后重新读
                self.write_cfg(d, "111", "-novid -gamestateintegration")
                os.utime(a, (os.path.getmtime(a) + 5,) * 2)
                res = gsi.launch_options([b])
                self.assertTrue(res[0]["has_flag"])
                self.assertEqual(gsi.launch_hints(res), [])


class CheckFlagTest(unittest.TestCase):
    def problem(self, options):
        return gsi.check_flag(options)["problem"], gsi.check_flag(options)["found"]

    def test_ok(self):
        for s in ("-gamestateintegration", "-perfectworld -gamestateintegration", " -novid\t-gamestateintegration "):
            self.assertTrue(gsi.check_flag(s)["ok"], s)

    def test_missing(self):
        for s in ("", None, "-novid -console", "-integration -perfectworld"):
            self.assertEqual(self.problem(s), ("missing", None), s)

    def test_common_mistakes(self):
        cases = {
            "-perfectworld -gamestateintergration": ("typo", "-gamestateintergration"),
            "-gamestate_integration": ("typo", "-gamestate_integration"),
            "－gamestateintegration": ("width", "－gamestateintegration"),  # 全角减号
            "—gamestateintegration": ("width", "—gamestateintegration"),  # 中文破折号
            "-ｇａｍｅｓｔａｔｅｉｎｔｅｇｒａｔｉｏｎ": ("width", "-ｇａｍｅｓｔａｔｅｉｎｔｅｇｒａｔｉｏｎ"),
            "-perfectworld\u3000-gamestateintegration": ("space", "-perfectworld\u3000-gamestateintegration"),
            "-novid\u00a0-gamestateintegration": ("space", "-novid\u00a0-gamestateintegration"),
            "-GameStateIntegration": ("case", "-GameStateIntegration"),
            "gamestateintegration": ("prefix", "gamestateintegration"),
            "--gamestateintegration": ("prefix", "--gamestateintegration"),
            "+gamestateintegration": ("prefix", "+gamestateintegration"),
            "-perfectworld-gamestateintegration": ("glued", "-perfectworld-gamestateintegration"),
            '"-gamestateintegration"': ("glued", '"-gamestateintegration"'),
        }
        for s, want in cases.items():
            self.assertEqual(self.problem(s), want, s)

    def test_most_specific_problem_wins(self):
        self.assertEqual(self.problem("-gamestateintergration －gamestateintegration")[0], "width")

    def test_hint_text(self):
        hint = gsi.flag_hint(gsi.check_flag("－gamestateintegration"))
        self.assertIn("「－gamestateintegration」，用了全角或中文符号", hint)
        self.assertIn("要写成 -gamestateintegration", hint)
        self.assertEqual(gsi.flag_hint(gsi.check_flag("-novid")), "Steam 启动选项里没有 -gamestateintegration。")

    def test_launch_hints(self):
        ok = {"account": "1", "has_flag": True, "flag": gsi.check_flag("-gamestateintegration")}
        bad = {"account": "2", "has_flag": False, "flag": gsi.check_flag("-novid")}
        self.assertEqual(gsi.launch_hints([]), [])  # 一个账号都没读到：不提示
        self.assertEqual(gsi.launch_hints([ok, bad]), [])  # 有一个账号写对了
        generic = gsi.launch_hints([bad])
        self.assertEqual(len(generic), 1)
        self.assertIn("Steam 可能还没写进设置文件", generic[0])
        self.assertEqual(gsi.launch_hints([bad], generic=False), [])


if __name__ == "__main__":
    unittest.main()
