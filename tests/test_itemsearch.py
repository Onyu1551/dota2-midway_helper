"""「商店选装」搜索的纯逻辑（midway/itemsearch.py）：归一化、关键字、过滤分组；真实数据里的常用叫法。"""
import json
import os
import unittest

from midway import advisor, floater, itemsearch, paths
from tests.test_advisor import GAMEDATA, TUJIAN, state


def tile(name, cn, en="", kind="item", pct=0.0, **kw):
    return dict({"name": name, "cn": cn, "en": en, "kind": kind, "pct": pct, "price": 0, "watched": False,
                 "owned": False, "pct_text": "", "hot": False}, **kw)


GRID = {
    "groups": [
        {"title": "专属古董", "kind": "antique", "tiles": [
            tile("item_dc_trident", "三叉戟", "Trident", "antique", 30),
            tile("item_dc_apex", "极", "Apex", "antique", 10),
        ]},
        {"title": "常规成品", "kind": "item", "tiles": [
            tile("item_black_king_bar", "黑皇杖", "Black King Bar", pct=40),
            tile("item_greater_crit", "代达罗斯之殇", "Daedalus", pct=20),
            tile("item_ultimate_scepter", "阿哈利姆神杖", "Aghanim's Scepter", pct=10),
        ]},
    ],
    "others": [tile(f"item_other_{i:02d}", f"其他杖{i:02d}", f"Other Staff {i}") for i in range(20)]
              + [tile("item_lesser_crit", "水晶剑", "Crystalys")],
}


def names(shown):
    return [[t["name"] for t in g["tiles"]] for g in shown["groups"]]


class NormTest(unittest.TestCase):
    def test_norm_and_acronym(self):
        self.assertEqual(itemsearch.norm("  Black King_Bar "), "blackkingbar")
        self.assertEqual(itemsearch.norm("Eul's Scepter-of·Divinity"), "eulsscepterofdivinity")
        self.assertEqual(itemsearch.acronym("Black King Bar"), "bkb")
        self.assertEqual(itemsearch.acronym("Eul's Scepter of Divinity"), "esod")
        self.assertEqual(itemsearch.acronym("Daedalus"), "")  # 一个单词不生成缩写
        self.assertEqual(itemsearch.internal("item_greater_crit"), "greater_crit")

    def test_keys_and_rank(self):
        ks = itemsearch.keys("item_greater_crit", "代达罗斯之殇", "Daedalus")
        self.assertIn("greatercrit", ks)
        self.assertIn("大炮", ks)  # 别名
        self.assertEqual(itemsearch.rank("daedalus", ks), 0)
        self.assertEqual(itemsearch.rank("代达", ks), 1)
        self.assertEqual(itemsearch.rank("crit", ks), 2)
        self.assertIsNone(itemsearch.rank("bkb", ks))
        self.assertIsNone(itemsearch.rank("", ks))


class FilterGridTest(unittest.TestCase):
    def test_empty_query_keeps_pool_groups(self):
        for q in ("", "   "):
            shown = itemsearch.filter_grid(GRID, q)
            self.assertEqual([g["title"] for g in shown["groups"]], ["专属古董", "常规成品"])  # 不出现「其他装备」
            self.assertEqual(names(shown), names(GRID))
            self.assertFalse(shown["empty"])

    def test_cn_en_internal_and_case(self):
        cases = {
            "三叉戟": "item_dc_trident", "代达": "item_greater_crit", "DAEDALUS": "item_greater_crit",
            "Daedalus": "item_greater_crit", "crit": "item_greater_crit", "greater_crit": "item_greater_crit",
            "神杖": "item_ultimate_scepter", "BKB": "item_black_king_bar", "black king": "item_black_king_bar",
            "大炮": "item_greater_crit", "trident": "item_dc_trident",
        }
        for q, want in cases.items():
            shown = itemsearch.filter_grid(GRID, q)
            pool = [n for g in shown["groups"] if g["kind"] != "other" for n in (t["name"] for t in g["tiles"])]
            self.assertEqual(pool[:1], [want], q)

    def test_pool_first_then_others_capped(self):
        shown = itemsearch.filter_grid(GRID, "杖")
        # 本英雄池里的黑皇杖、神杖在前，按原来的选取率顺序；其他装备最多 OTHER_LIMIT 个
        self.assertEqual([g["title"] for g in shown["groups"]], ["常规成品", itemsearch.OTHER_TITLE])
        self.assertEqual(names(shown)[0], ["item_black_king_bar", "item_ultimate_scepter"])
        other = shown["groups"][1]
        self.assertEqual(len(other["tiles"]), itemsearch.OTHER_LIMIT)
        self.assertEqual(other["more"], 20 - itemsearch.OTHER_LIMIT)
        self.assertEqual(shown["hits"], 2 + itemsearch.OTHER_LIMIT)

    def test_others_only_and_exact_first(self):
        shown = itemsearch.filter_grid(GRID, "crit")
        self.assertEqual(names(shown), [["item_greater_crit"], ["item_lesser_crit"]])  # 池内优先，池外补充
        self.assertEqual(shown["groups"][1]["more"], 0)
        shown = itemsearch.filter_grid(GRID, "水晶剑")
        self.assertEqual([g["kind"] for g in shown["groups"]], ["other"])
        # 完全相同排在前缀、子串前面
        g = {"groups": [{"title": "t", "kind": "item", "tiles": [tile("item_x2", "极限"), tile("item_x1", "极")]}]}
        self.assertEqual(names(itemsearch.filter_grid(g, "极")), [["item_x1", "item_x2"]])

    def test_no_match(self):
        shown = itemsearch.filter_grid(GRID, "不存在的东西")
        self.assertTrue(shown["empty"])
        self.assertEqual(shown["groups"], [])
        self.assertEqual(itemsearch.EMPTY_TEXT, "没有找到匹配的装备")

    def test_en_lookup_when_tile_has_no_en(self):
        g = {"groups": [{"title": "t", "kind": "item", "tiles": [{"name": "item_q", "cn": "某物"}]}]}
        self.assertTrue(itemsearch.filter_grid(g, "quux")["empty"])
        shown = itemsearch.filter_grid(g, "quux", en_of=lambda n: "Quux Rod")
        self.assertEqual(names(shown), [["item_q"]])


class AdvisorOthersTest(unittest.TestCase):
    """advisor 给出 pool_others（全模式能收藏、不在本英雄池的成品和古董），shop_grid 把它放进 others。"""

    def test_pool_others(self):
        cat = advisor.Catalog(GAMEDATA, TUJIAN)
        self.assertEqual(itemsearch.collectible(cat), ["item_apex", "item_c", "item_cloak", "item_d", "item_vambrace"])
        a = advisor.analyze(cat, state("item_vambrace", hero="npc_dota_hero_x"), watch=["item_cloak"])
        others = {p["name"]: p for p in a["pool_others"]}
        self.assertEqual(set(others), {"item_cloak", "item_vambrace"})
        self.assertTrue(others["item_cloak"]["watched"])
        self.assertTrue(others["item_vambrace"]["owned"])
        self.assertEqual(others["item_cloak"]["kind"], "antique")
        a["status"] = {"mode": "gsi", "connected": True, "notes": []}
        g = floater.shop_grid(a)
        self.assertEqual({t["name"] for t in g["others"]}, {"item_cloak", "item_vambrace"})
        self.assertEqual(g["watched"], 1)  # 池外收藏的也算进「已收藏」
        shown = itemsearch.filter_grid(g, "斗篷")
        self.assertEqual(names(shown), [["item_cloak"]])
        self.assertEqual(advisor.analyze(cat, state(hero=None))["pool_others"], [])


HAVE = os.path.isfile(paths.GAMEDATA_JSON) and os.path.isfile(paths.TUJIAN_JSON)


@unittest.skipUnless(HAVE, "需要先运行一次 python run.py --check 生成数据")
class RealDataSearchTest(unittest.TestCase):
    def test_common_names_hit(self):
        def load(p):
            with open(p, encoding="utf-8") as f:
                return json.load(f)

        cat = advisor.Catalog(load(paths.GAMEDATA_JSON), load(paths.TUJIAN_JSON))
        tiles = [{"name": n, "cn": cat.cn(n), "en": cat.items[n].get("en") or ""} for n in itemsearch.collectible(cat)]
        grid = {"groups": [], "others": tiles}
        for q, want in {"大炮": "item_greater_crit", "代达": "item_greater_crit", "crit": "item_greater_crit",
                        "daedalus": "item_greater_crit", "神杖": "item_ultimate_scepter",
                        "bkb": "item_black_king_bar", "三叉戟": "item_dc_trident"}.items():
            got = [t["name"] for g in itemsearch.filter_grid(grid, q, limit=99)["groups"] for t in g["tiles"]]
            self.assertIn(want, got, q)


if __name__ == "__main__":
    unittest.main()
