"""「使用所有英雄在木偶王或更高难度下击败科里奥克奇」：英雄清单、规则、成就记录推导与兼容、接口、本局英雄状态、头像。"""
import json
import os
import tempfile
import threading
import unittest
import urllib.request
from unittest import mock

from midway import achievements as ach
from midway import advisor, floater, paths, server
from midway.icons import IconStore
from midway.progress import Progress
from tests.test_advisor import GAMEDATA, TUJIAN

HEROES = [f"npc_dota_hero_h{i:02d}" for i in range(31)]
POOLS = {f"h{i:02d}": {"npc": n, "souvenirs": [], "flex_souvenirs": []} for i, n in enumerate(HEROES)}
POOLS["bad"] = {"npc": "something_else"}
DEFS = {"list": [{"id": ach.HERO_ALL, "cn": "使用所有英雄在木偶王或更高难度下击败科里奥克奇"},
                 {"id": ach.ALL, "cn": "完成所有成就"}],
        "antiques": [], "heroes": HEROES,
        "hero_rule": {"prefix": "dark_carnival_ach_beat_a5_hero_", "min_ascension": 4, "whole": True}}


class HeroRuleTest(unittest.TestCase):
    def test_list_rule_and_dc_suffix(self):
        self.assertEqual(ach.hero_list(POOLS), HEROES)
        r = ach.hero_rule([{"m_eType": "EDarkCarnivalAchievementRequirement_EventActionCollection",
                            "m_sEventActionPrefix": "dark_carnival_ach_beat_a5_hero_",
                            "m_eCondition": "EDarkCarnivalAchievementCondition_BeatWithHero",
                            "m_nMinAscension": 4, "m_bRequireWholeCollection": True}])
        self.assertEqual((r["min_ascension"], r["whole"]), (ach.PUPPET_KING, True))
        self.assertIsNone(ach.hero_rule([]))
        self.assertEqual(ach.base_hero("npc_dota_hero_axe_dc"), "npc_dota_hero_axe")
        self.assertEqual(ach.base_hero("npc_dota_hero_axe"), "npc_dota_hero_axe")


@unittest.skipUnless(paths.dota_dir() and os.path.isfile(paths.GAMEDATA_JSON), "需要本机 Dota 2 和提取好的游戏数据")
class RealHeroesTest(unittest.TestCase):
    def test_31_heroes_with_names_and_icons(self):
        from midway.vpk import VPK
        with open(paths.GAMEDATA_JSON, encoding="utf-8") as f:
            gd = json.load(f)
        vpk = VPK(paths.game_paths(paths.dota_dir())["main_vpk"])
        d = ach.build(vpk, {}, {}, gd["items"], log=lambda m: None, pools=gd["pools"])
        self.assertEqual(len(d["heroes"]), 31)
        self.assertEqual(d["hero_rule"]["min_ascension"], 4)  # 难度 4 = 木偶王
        self.assertEqual(d["hero_rule"]["prefix"], "dark_carnival_ach_beat_a5_hero_")
        for npc in d["heroes"]:
            h = gd["heroes"][npc]
            self.assertTrue(h.get("cn") and h.get("en"), npc)
            self.assertTrue(h.get("icon"), npc)
        self.assertEqual(gd["heroes"]["npc_dota_hero_bex"]["cn"], "贝格至友")
        with tempfile.TemporaryDirectory() as tmp:
            store = IconStore(paths.dota_dir(), gd["items"], "test", root=tmp, heroes=gd["heroes"])
            png = store.png("npc_dota_hero_axe")
            self.assertTrue(png and png.startswith(b"\x89PNG"))
            self.assertIsNone(store.png("npc_dota_hero_nope"))


class IconNameTest(unittest.TestCase):
    def test_hero_names_allowed_without_breaking_items(self):
        s = IconStore(None, {"item_a": {"icon": "vpk:x"}}, "t", heroes={"npc_dota_hero_a": {"icon": "vpk:y"},
                                                                        "npc_dota_hero_b": {"cn": "无图"}})
        self.assertTrue(s.has("item_a"))
        self.assertTrue(s.has("npc_dota_hero_a"))
        self.assertFalse(s.has("npc_dota_hero_b"))
        self.assertIsNone(s.png("../npc_dota_hero_a"))


class ProgressHeroTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "progress.json")

    def make(self, defs=DEFS, pools=None):
        return Progress(self.path, defs, {}, log=lambda *a: None, pools=pools,
                        hero_name_of=lambda n: "英雄" + n[-2:])

    def row(self, s, aid):
        return next(r for r in s["achievements"] if r["id"] == aid)

    def test_31_heroes_derive_achievement(self):
        p = self.make()
        self.assertFalse(p.set_hero("npc_dota_hero_zzz", True))
        for n in HEROES[:30]:
            self.assertTrue(p.set_hero(n, True))
        s = p.summary()
        self.assertEqual((s["heroes"]["count"], s["heroes"]["total"], s["heroes"]["complete"]), (30, 31, False))
        self.assertFalse(self.row(s, ach.HERO_ALL)["done"])
        self.assertTrue(p.set_hero(HEROES[30] + "_dc", True))  # GSI 里带 _dc 后缀也认
        s = p.summary()
        self.assertTrue(s["heroes"]["complete"])
        self.assertTrue(self.row(s, ach.HERO_ALL)["auto"])
        self.assertTrue(self.row(s, ach.ALL)["auto"])  # 参与「完成所有成就」
        self.assertEqual(s["heroes"]["items"][0], {"npc": HEROES[0], "cn": "英雄00", "done": True, "how": "manual",
                                                    "at": s["heroes"]["items"][0]["at"]})
        p.set_hero(HEROES[0], False)
        self.assertFalse(self.row(p.summary(), ach.HERO_ALL)["done"])

    def test_hero_status_and_compat(self):
        with open(self.path, "w", encoding="utf-8") as f:  # 旧记录：没有 heroes、souvenirs
            json.dump({"version": 1, "current": None, "profiles": {"default": {"antiques": {}, "done": {}}}}, f)
        p = self.make({"list": DEFS["list"], "antiques": []}, POOLS)  # 旧 gamedata：没有 heroes 清单
        self.assertEqual(p.summary()["heroes"]["total"], 31)
        self.assertEqual(p.summary()["heroes"]["min_ascension"], ach.PUPPET_KING)
        st = p.hero_status(HEROES[3] + "_dc")
        self.assertEqual(st, {"npc": HEROES[3], "cn": "英雄03", "counted": True, "done": False})
        p.set_hero(HEROES[3], True)
        self.assertTrue(p.hero_status(HEROES[3])["done"])
        self.assertFalse(p.hero_status("npc_dota_hero_other")["counted"])
        self.assertIsNone(p.hero_status(None))
        with open(self.path, encoding="utf-8") as f:
            self.assertIn(HEROES[3], json.load(f)["profiles"]["default"]["heroes"])

    def test_gsi_never_auto_ticks(self):
        """GSI 不给难度：看到英雄、打完一局都不会自动记木偶王+。"""
        p = self.make()
        p.observe({"player": {"accountid": "1"}, "hero": {"name": HEROES[0]},
                   "map": {"game_state": server.POST_GAME, "win_team": "radiant"}}, [])
        self.assertEqual(p.summary()["heroes"]["count"], 0)


class FloaterLineTest(unittest.TestCase):
    def test_compact_line_only_when_pending(self):
        adv = {"hero": {"npc": "x", "puppet": {"counted": True, "done": False, "post_game": False}},
               "progress": {"heroes": {"count": 3, "total": 31, "complete": False}}}
        line = floater.puppet_line(adv)
        self.assertEqual("".join(t for t, *_ in line), "成就：木偶王+ 本局英雄未通关 · 已通关 3/31")
        adv["hero"]["puppet"]["post_game"] = True
        self.assertIn("标记本局英雄", "".join(t for t, *_ in floater.puppet_line(adv)))
        adv["hero"]["puppet"]["done"] = True
        self.assertIsNone(floater.puppet_line(adv))
        adv["hero"]["puppet"] = {"counted": False, "done": False}
        self.assertIsNone(floater.puppet_line(adv))
        self.assertIsNone(floater.puppet_line({}))


class HeroApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._log_patch = mock.patch.object(paths, "LOG_DIR", cls._tmp.name)
        cls._log_patch.start()
        heroes = ["npc_dota_hero_x", "npc_dota_hero_y"]
        prog = Progress(os.path.join(cls._tmp.name, "progress.json"),
                        {"list": [{"id": ach.HERO_ALL, "cn": "全英雄"}], "antiques": [], "heroes": heroes},
                        GAMEDATA["items"], log=lambda *a: None)
        cls.app = server.App(advisor.Catalog(GAMEDATA, TUJIAN), "T", log=lambda *a: None, progress=prog)
        cls.httpd, cls.stop = server.serve(cls.app, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.stop.set()
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls._log_patch.stop()
        cls._tmp.cleanup()

    def post(self, path, obj):
        req = urllib.request.Request(self.base + path, data=json.dumps(obj).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    def gsi(self, hero, state="DOTA_GAMERULES_STATE_GAME_IN_PROGRESS"):
        with open(os.path.join(os.path.dirname(__file__), "fixtures", "gsi_sample.json"), encoding="utf-8") as f:
            p = json.load(f)
        p["auth"]["token"] = "T"
        p["hero"]["name"] = hero
        p.setdefault("map", {})["game_state"] = state
        self.post("/gsi", p)

    def test_current_hero_flow(self):
        self.gsi("npc_dota_hero_x")
        adv = self.app.advice()
        cur = adv["progress"]["heroes"]["current"]
        self.assertEqual((cur["npc"], cur["counted"], cur["done"], cur["post_game"]), ("npc_dota_hero_x", True, False, False))
        self.assertEqual(adv["hero"]["puppet"]["done"], False)
        self.gsi("npc_dota_hero_x", server.POST_GAME)
        self.assertTrue(self.app.advice()["progress"]["heroes"]["current"]["post_game"])  # 对局结束：按钮更显眼
        self.assertEqual(self.app.advice()["progress"]["heroes"]["count"], 0)  # 不自动记
        self.assertTrue(self.post("/api/progress/hero", {"id": "current", "value": True})["ok"])  # 一键记录本局英雄
        adv = self.app.advice()
        self.assertTrue(adv["progress"]["heroes"]["current"]["done"])
        self.assertTrue(self.post("/api/progress/hero", {"id": "npc_dota_hero_y", "value": True})["ok"])
        adv = self.app.advice()
        self.assertTrue(adv["progress"]["heroes"]["complete"])
        self.assertTrue(next(r for r in adv["progress"]["achievements"] if r["id"] == ach.HERO_ALL)["auto"])
        self.assertTrue(self.post("/api/progress", {"type": "hero", "id": "npc_dota_hero_y", "value": False})["ok"])
        self.assertFalse(self.post("/api/progress/hero", {"id": "npc_dota_hero_nope", "value": True})["ok"])
        self.assertEqual(self.app.advice()["progress"]["heroes"]["count"], 1)


if __name__ == "__main__":
    unittest.main()
