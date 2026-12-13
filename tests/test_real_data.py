"""用本机真实提取的数据做校验：与图鉴交叉核对古董配方，并跑几个已知的合成场景。
没有 data/gamedata.json 或 data/tujian.json 时自动跳过。"""
import json
import os
import struct
import tempfile
import unittest
from collections import Counter

from midway import advisor, paths


def _load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


HAVE = os.path.isfile(paths.GAMEDATA_JSON) and os.path.isfile(paths.TUJIAN_JSON)


@unittest.skipUnless(HAVE, "需要先运行一次 python run.py --check 生成数据")
class RealDataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gd = _load(paths.GAMEDATA_JSON)
        cls.tj = _load(paths.TUJIAN_JSON)
        cls.cat = advisor.Catalog(cls.gd, cls.tj)

    def inv(self, *names):
        return [{"name": n, "loc": "inventory", "slot": f"slot{i}"} for i, n in enumerate(names)]

    def test_antique_recipes_match_tujian(self):
        """图鉴里每个古董的配方路线（组件多重集合 + 卷轴价）都应能在游戏文件中找到。"""
        mismatches = []
        antiques = {k: v for k, v in self.tj["items"].items() if v["kind"] == "antique"}
        self.assertGreaterEqual(len(antiques), 20)
        for name, t in antiques.items():
            game = self.gd["items"].get(name)
            if not game:
                mismatches.append(f"{name}: 游戏文件中不存在")
                continue
            # 游戏配方里的 item_xxx* 表示「该物品的任意变体/等级」，图鉴写成不带 * 的名字
            game_routes = {(tuple(sorted(Counter(p.rstrip("*") for p in r["parts"]).items())), r["scroll"])
                           for r in game["recipes"]}
            for comps in t["recipe"] or []:
                key = (tuple(sorted(Counter(comps).items())), t["scroll"] or 0)
                if key not in game_routes:
                    mismatches.append(f"{name}: 图鉴路线 {comps}+{t['scroll']} 不在游戏配方 {game_routes}")
        self.assertEqual(mismatches, [])

    def test_names_match_tujian(self):
        diff = []
        for name, t in self.tj["items"].items():
            if t["kind"] in ("antique", "item") and name in self.gd["items"] and t["cn"]:
                ours = self.cat.cn(name)
                if ours != t["cn"]:
                    diff.append((name, ours, t["cn"]))
        self.assertLessEqual(len(diff), 3, diff)

    def test_minotaur_horn_for_legion_commander(self):
        # 古董不能从物品栏合成：配件齐了进「等商店刷出」，不进「现在就能合成」
        adv = advisor.analyze(self.cat, {"hero_name": "npc_dota_hero_legion_commander", "gold": 0,
                                         "items": self.inv("item_sange", "item_vanguard", "item_wind_lace"),
                                         "abilities": []})
        self.assertNotIn("item_dc_minotaur_horn", [e["name"] for e in adv["craftable"]])
        horn = next(e for e in adv["ready"] if e["name"] == "item_dc_minotaur_horn")
        self.assertEqual(horn["cn"], "恶牛角")
        self.assertTrue(horn["in_pool"])
        self.assertEqual(horn["scroll_total"], 0)
        self.assertEqual([s["name"] for s in horn["offer_steps"]], ["item_dc_minotaur_horn"])

    def test_vambrace_from_two_bracers(self):
        adv = advisor.analyze(self.cat, {"hero_name": "npc_dota_hero_crystal_maiden", "gold": 1000,
                                         "items": self.inv("item_bracer", "item_bracer"), "abilities": []})
        v = next(e for e in adv["ready"] if e["name"] == "item_dc_vambrace")
        self.assertEqual(v["scroll_total"], 990)
        self.assertTrue(v["affordable"])
        self.assertIn("item_dc_apex", [x["name"] for x in v["leads_to"]])

    def test_regular_item_craftable_from_inventory(self):
        adv = advisor.analyze(self.cat, {"hero_name": "npc_dota_hero_crystal_maiden", "gold": 1000,
                                         "items": self.inv("item_circlet", "item_gauntlets"), "abilities": []})
        b = next(e for e in adv["craftable"] if e["name"] == "item_bracer")
        self.assertEqual(b["offer_steps"], [])
        self.assertNotIn("item_bracer", [e["name"] for e in adv["ready"]])

    def test_every_antique_is_shop_only(self):
        anti = [n for n, it in self.gd["items"].items() if it["kind"] == "antique"]
        self.assertGreaterEqual(len(anti), 26)
        self.assertEqual([n for n in self.gd["achievements"]["antiques"] if not self.gd["items"][n]["exclude_craft"]], [])

    def test_game_pools(self):
        pools = self.gd.get("pools") or {}
        self.assertEqual(len(pools), len(self.tj["heroes"]))
        for hid, p in pools.items():
            for key in ("items", "antiques", "souvenirs", "flex_souvenirs"):
                self.assertTrue(p[key], f"{hid} 的 {key} 为空")
                for n in p[key]:
                    self.assertIn(n, self.gd["items"], f"{hid} 的 {key} 里 {n} 不在游戏数据中")
            for n in p["souvenirs"]:
                self.assertTrue(self.gd["items"][n].get("stats"), f"纪念品 {n} 没有说明")
        # 图鉴和客户端是同一版本时，商店池应该完全一致
        if self.tj.get("game_version") == self.gd["game"]["client_version"]:
            for h in self.tj["heroes"]:
                self.assertEqual(pools[h["id"]]["items"], h["pools"]["items"], h["id"])
                self.assertEqual(pools[h["id"]]["antiques"], h["pools"]["antiques"], h["id"])

    def test_shop_rules_and_limited_offers(self):
        shop = self.gd.get("shop") or {}
        for k in ("upgrade", "antique_completable", "not_affordable", "antique"):
            self.assertIsInstance(shop["weights"][k], (int, float), k)
        lim = shop["limited"]
        self.assertGreaterEqual(len(lim["items"]), 10)
        self.assertTrue(all(n in self.gd["items"] for n in lim["items"]))
        # 部分特惠物品对特定英雄换成升级版：看建议里换没换
        hero_npc, base, up = next((h, b, u) for b, m in lim["upgrades"].items() for h, u in m.items())
        hero = self.cat.hero(hero_npc)
        adv = advisor.analyze(self.cat, {"hero_name": hero_npc, "gold": 3000, "items": [], "abilities": []})
        row = next(r for r in adv["limited"]["items"] if r["name"] == up)
        self.assertEqual(row["base"], base, hero["id"])
        self.assertLess(row["sale"], row["price"])

    def test_achievement_definitions(self):
        a = self.gd.get("achievements") or {}
        self.assertEqual(a.get("source"), "vdata")
        ids = [x["id"] for x in a["list"]]
        self.assertEqual(len(ids), 28)
        self.assertEqual(ids[0], "play_the_mode")
        self.assertEqual(ids[-1], "all_achievements")
        by_id = {x["id"]: x for x in a["list"]}
        self.assertEqual(by_id["discover_all_antiques"]["cn"], "打造22件不同的古董")
        self.assertEqual(by_id["discover_all_antiques"]["target"], 22)
        self.assertTrue(by_id["reach_aghanim"]["secret"])
        self.assertNotIn("<", by_id["beat_ascension_0"]["cn"])
        # 计入清单：26 件，含 臂甲，不含 仙灵饰品 这类中间件
        self.assertEqual(len(a["antiques"]), 26)
        self.assertIn("item_dc_vambrace", a["antiques"])
        self.assertNotIn("item_dc_fairy_trinket", a["antiques"])

    def test_item_stats_and_icons(self):
        horn = self.gd["items"]["item_dc_minotaur_horn"]
        st = horn["stats"]
        self.assertIn({"sign": "+", "value": "20", "label": "力量"}, st["lines"])
        self.assertIn({"sign": "+", "value": "25%", "label": "减速抗性"}, st["lines"])
        self.assertEqual(st["abilities"][0]["title"], "主动：奔袭冲撞")
        self.assertEqual(st["cooldown"], "16")
        missing = [n for n in self.gd["achievements"]["antiques"] if not self.gd["items"][n].get("icon")]
        self.assertEqual(missing, [])
        from midway.icons import IconStore
        with tempfile.TemporaryDirectory() as d:
            store = IconStore(self.gd["game"]["dota_dir"], self.gd["items"], "test", root=d)
            for name in ("item_dc_minotaur_horn", "item_dc_trident", "item_sange"):
                png = store.png(name)
                self.assertTrue(png and png.startswith(b"\x89PNG"), name)
                self.assertEqual(struct.unpack(">II", png[16:24]), (88, 64))

    def test_every_hero_pool_resolves(self):
        for h in self.tj["heroes"]:
            for n in h["pools"]["antiques"] + h["pools"]["items"]:
                self.assertIn(n, self.gd["items"], f"{h['id']} 的商店池物品 {n} 不在游戏数据中")


if __name__ == "__main__":
    unittest.main()
