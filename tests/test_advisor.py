import unittest

from midway import advisor


def item(cn, cost, kind="item", recipes=None, into=None):
    return {"cn": cn, "en": cn, "cost": cost, "kind": kind, "purchasable": True, "custom": False,
            "recipes": recipes or [], "into": into or []}


def route(parts, scroll):
    return {"parts": parts, "scroll": scroll, "recipe_item": "item_recipe_x"}


GAMEDATA = {
    "items": {
        "item_a": item("甲", 100, into=["item_c"]),
        "item_b": item("乙", 200, into=["item_c"]),
        "item_c": item("丙", 350, recipes=[route(["item_a", "item_b"], 50)], into=["item_d"]),
        "item_e": item("戊", 400, into=["item_d"]),
        "item_d": item("丁古董", 1000, kind="antique", recipes=[route(["item_c", "item_e"], 100)]),
        "item_bracer": item("护腕", 505, into=["item_vambrace"]),
        "item_vambrace": item("臂甲", 2000, kind="antique", recipes=[route(["item_bracer", "item_bracer"], 990)],
                              into=["item_apex"]),
        "item_reaver": item("掠夺者之斧", 2800, into=["item_apex"]),
        "item_apex": item("极", 7800, kind="antique", recipes=[route(["item_vambrace", "item_reaver"], 3000)]),
        "item_solar": item("炎阳纹章", 2575, into=["item_cloak"]),
        "item_glimmer_cape": item("微光披风", 2150, into=["item_cloak"]),
        "item_cloak": item("斗篷", 5925, kind="antique", recipes=[route(["item_solar", "item_glimmer_cape*"], 1200)]),
        "item_dagon": item("达贡之神力", 2700, into=["item_dagon_2"]),
        "item_dagon_2": item("达贡之神力", 3800, recipes=[route(["item_dagon", "item_recipe_dagon"], 0)]),
        "item_recipe_dagon": item("图纸（达贡之神力）", 1100, kind="recipe"),
        "item_old": item("停用物品", 10, recipes=[route(["item_a", "item_e"], 1)]),
    },
    "heroes": {},
}
GAMEDATA["items"]["item_a"]["into"].append("item_old")

TUJIAN = {
    "aug_tiers": ["普通", "罕见", "稀有", "传说"],
    "heroes": [{
        "id": "hero_x", "npc": "npc_dota_hero_x", "dc": "npc_dota_hero_x_dc", "cn": "测试英雄", "en": "X",
        "pools": {"items": ["item_c"], "antiques": ["item_d", "item_apex"]},
        "abilities": [{"id": "x_q", "cn": "一技能"}, {"id": "x_w", "cn": "二技能"}, {"id": "x_r", "cn": "大招", "ultimate": True}],
        "augments": [
            {"id": "item_dark_carnival_affix_x_q_dmg", "ability": "x_q", "ability_cn": "一技能",
             "rows": [{"label": "伤害", "tiers": ["1", "2", "3", "4"]}]},
            {"id": "item_dark_carnival_affix_x_r_cd", "ability": "x_r", "ability_cn": "大招",
             "rows": [{"label": "冷却时间降低", "tiers": ["5", "10", "15", "20"]}]},
        ],
    }],
    "generic_augments": [{"id": "item_dark_carnival_affix_item_stat_bonus", "cn": "物品基础属性", "desc": "", "rows": []}],
    "items": {k: {"cn": v["cn"], "kind": v["kind"]} for k, v in GAMEDATA["items"].items() if k != "item_old"},
}


def state(*names, hero=None, gold=None, abilities=None):
    return {"hero_name": hero, "gold": gold, "abilities": abilities or [],
            "items": [{"name": n, "loc": "inventory", "slot": f"slot{i}"} for i, n in enumerate(names)]}


class AdvisorTest(unittest.TestCase):
    def setUp(self):
        self.cat = advisor.Catalog(GAMEDATA, None)
        self.cat_tj = advisor.Catalog(GAMEDATA, TUJIAN)

    def names(self, lst):
        return [e["name"] for e in lst]

    def test_craftable_direct(self):
        adv = advisor.analyze(self.cat, state("item_a", "item_b", gold=40))
        c = next(e for e in adv["craftable"] if e["name"] == "item_c")
        self.assertEqual(c["scroll_total"], 50)
        self.assertFalse(c["affordable"])
        self.assertEqual(c["missing"], [])

    def test_multi_step_craft(self):
        adv = advisor.analyze(self.cat, state("item_a", "item_b", "item_e", gold=1000))
        d = next(e for e in adv["craftable"] if e["name"] == "item_d")
        self.assertEqual([s["name"] for s in d["steps"]], ["item_c", "item_d"])
        self.assertEqual(d["scroll_total"], 150)
        self.assertTrue(d["affordable"])

    def test_near_and_shopping(self):
        adv = advisor.analyze(self.cat, state("item_a", gold=500))
        c = next(e for e in adv["near"] if e["name"] == "item_c")
        self.assertEqual(c["missing"], [{"name": "item_b", "cn": "乙", "cost": 200}])
        self.assertEqual(c["remaining"], 250)
        shop = {s["name"]: s for s in adv["shopping"]}
        self.assertIn("item_b", shop)
        self.assertEqual([t["name"] for t in shop["item_b"]["completes"]], ["item_c"])
        self.assertTrue(shop["item_b"]["affordable"])

    def test_duplicate_components(self):
        adv = advisor.analyze(self.cat, state("item_bracer"))
        v = next(e for e in adv["near"] if e["name"] == "item_vambrace")
        self.assertEqual([m["name"] for m in v["missing"]], ["item_bracer"])
        adv2 = advisor.analyze(self.cat, state("item_bracer", "item_bracer"))
        v2 = next(e for e in adv2["craftable"] if e["name"] == "item_vambrace")
        self.assertEqual(v2["used"], [{"name": "item_bracer", "cn": "护腕", "count": 2}])

    def test_wildcard_component(self):
        g = dict(GAMEDATA["items"]["item_glimmer_cape"])
        data = {"items": dict(GAMEDATA["items"], item_glimmer_cape_dc=g), "heroes": {}}
        data["items"]["item_solar"] = dict(data["items"]["item_solar"])
        cat = advisor.Catalog(data, None)
        adv = advisor.analyze(cat, state("item_solar", "item_glimmer_cape_dc"))
        self.assertIn("item_cloak", self.names(adv["craftable"]))

    def test_recipe_part_and_level_names(self):
        plan = advisor.best_craft(self.cat, "item_dagon_2", advisor.Counter({"item_dagon": 1}))
        self.assertEqual([b.item for b in plan.leaves("buy")], ["item_recipe_dagon"])
        self.assertEqual(plan.cost, 1100)
        self.assertEqual(self.cat.cn("item_dagon_2"), "达贡之神力（2级）")
        self.assertEqual(self.cat.cn("item_dagon"), "达贡之神力（1级）")

    def test_hero_pool_and_intermediates(self):
        adv = advisor.analyze(self.cat_tj, state("item_bracer", "item_bracer", hero="npc_dota_hero_x_dc"))
        self.assertEqual(adv["hero"]["id"], "hero_x")
        v = next(e for e in adv["craftable"] if e["name"] == "item_vambrace")
        self.assertFalse(v["in_pool"])
        self.assertTrue(v["relevant"])
        self.assertEqual([x["name"] for x in v["leads_to"]], ["item_apex"])
        self.assertEqual(set(self.names(adv["pool_antiques"])), {"item_d", "item_apex"})

    def test_mode_filter_hides_disabled_recipes(self):
        adv = advisor.analyze(self.cat, state("item_a", "item_e"))
        self.assertIn("item_old", self.names(adv["craftable"]))
        adv_tj = advisor.analyze(self.cat_tj, state("item_a", "item_e", hero="npc_dota_hero_x"))
        self.assertNotIn("item_old", self.names(adv_tj["craftable"]))

    def test_augments_sorted_by_ability_level(self):
        abil = [{"name": "x_q", "level": 1}, {"name": "x_r", "level": 2}]
        adv = advisor.analyze(self.cat_tj, state("item_dark_carnival_affix_x_q_dmg", hero="npc_dota_hero_x", abilities=abil))
        groups = adv["augments"]["abilities"]
        self.assertEqual([g["id"] for g in groups], ["x_r", "x_q"])
        self.assertEqual(adv["augments"]["focus"], ["大招", "一技能"])
        self.assertEqual(adv["augments"]["owned"][0]["cn"], "一技能：伤害")

    def test_owned_antique_not_suggested_again(self):
        # 已有 丁古董：不能再出现在可合成/差一点/购买建议里，商店池里归到「已拥有」
        adv = advisor.analyze(self.cat_tj, state("item_d", "item_a", "item_b", "item_e", hero="npc_dota_hero_x"))
        self.assertNotIn("item_d", self.names(adv["craftable"]) + self.names(adv["near"]))
        self.assertNotIn("item_d", [t["name"] for s in adv["shopping"] for t in s["targets"]])
        self.assertEqual(adv["pool_owned"], [{"name": "item_d", "cn": "丁古董", "price": 1000, "owned": True,
                                              "watched": False, "pick": None}])
        self.assertNotIn("item_d", self.names(adv["pool_antiques"]))
        self.assertNotIn({"name": "item_d", "cn": "丁古董"},
                         [t for it in adv["inventory"] for t in it["into"]])

    def test_intermediate_only_for_owned_antique_is_demoted(self):
        # 已有 极：只用来做 极 的 臂甲 不再算「相关」，也不再提示「可升级为 极」
        adv = advisor.analyze(self.cat_tj, state("item_apex", "item_bracer", hero="npc_dota_hero_x"))
        self.assertNotIn("item_vambrace", self.names(adv["near"]))
        adv2 = advisor.analyze(self.cat_tj, state("item_apex", "item_bracer", "item_bracer", hero="npc_dota_hero_x"))
        v = next(e for e in adv2["craftable"] if e["name"] == "item_vambrace")
        self.assertFalse(v["relevant"])
        self.assertEqual(v["leads_to"], [])
        # 没有 极 时，臂甲照常是相关中间件
        adv3 = advisor.analyze(self.cat_tj, state("item_bracer", hero="npc_dota_hero_x"))
        self.assertIn("item_vambrace", self.names(adv3["near"]))

    def test_owned_items_outside_bag_ignored(self):
        st = state("item_a")
        st["items"].append({"name": "item_b", "loc": "neutral", "slot": "neutral0"})
        adv = advisor.analyze(self.cat, st)
        self.assertNotIn("item_c", self.names(adv["craftable"]))


def game_rules_data():
    """和真实游戏一样：古董标了不能从物品栏合成，带游戏文件里的商店池和商店规则。"""
    items = {k: dict(v) for k, v in GAMEDATA["items"].items()}
    for k, v in items.items():
        v["exclude_craft"] = v["kind"] == "antique"
    items["item_force_staff"] = item("原力法杖", 2200)
    items["item_force_boots"] = item("原力靴", 4800, kind="antique")
    pools = {
        "hero_x": {"npc": "npc_dota_hero_x", "items": ["item_c"], "antiques": ["item_d", "item_apex", "item_vambrace"],
                   "souvenirs": ["item_relic_a"], "flex_souvenirs": ["item_relic_b"]},
        "hero_y": {"npc": "npc_dota_hero_y", "items": [], "antiques": ["item_cloak"], "souvenirs": [], "flex_souvenirs": []},
    }
    items["item_relic_a"] = item("纪念品甲", 0, kind="souvenir")
    items["item_relic_b"] = item("纪念品乙", 0, kind="souvenir")
    shop = {"slots": 3, "weights": {"upgrade": 12.0, "antique_completable": 8.0, "not_affordable": 0.04},
            "limited": {"items": ["item_force_staff", "item_e"], "discount_pct": 20, "max_cost_pct_of_gold": 150,
                        "late_min_cost": 1200, "slot_weights": {"item": 63},
                        "upgrades": {"item_force_staff": {"npc_dota_hero_x": "item_force_boots"}}}}
    return {"items": items, "heroes": {"npc_dota_hero_y": {"cn": "游戏英雄乙", "en": "Y"}}, "pools": pools, "shop": shop}


class GameRulesTest(unittest.TestCase):
    def setUp(self):
        self.cat = advisor.Catalog(game_rules_data(), TUJIAN)

    def names(self, lst):
        return [e["name"] for e in lst]

    def test_shop_only_antique_waits_for_offer(self):
        adv = advisor.analyze(self.cat, state("item_a", "item_b", "item_e", hero="npc_dota_hero_x", gold=1000))
        self.assertIn("item_c", self.names(adv["craftable"]))  # 普通装备：物品栏直接合成
        self.assertNotIn("item_d", self.names(adv["craftable"]))
        d = next(e for e in adv["ready"] if e["name"] == "item_d")
        self.assertEqual([s["name"] for s in d["offer_steps"]], ["item_d"])
        self.assertEqual([s["name"] for s in d["steps"]], ["item_c", "item_d"])

    def test_intermediate_antique_needs_its_own_offer(self):
        adv = advisor.analyze(self.cat, state("item_bracer", "item_bracer", "item_reaver", hero="npc_dota_hero_x"))
        apex = next(e for e in adv["ready"] if e["name"] == "item_apex")
        self.assertEqual([s["name"] for s in apex["offer_steps"]], ["item_vambrace", "item_apex"])

    def test_game_pools_override_tujian(self):
        hx = self.cat.hero("npc_dota_hero_x_dc")
        self.assertEqual(hx["pools"]["antiques"], ["item_d", "item_apex", "item_vambrace"])
        self.assertEqual(hx["abilities"][0]["id"], "x_q")  # 技能和强化仍来自图鉴
        hy = self.cat.hero("npc_dota_hero_y")  # 图鉴里没有的英雄也能认出来
        self.assertEqual((hy["id"], hy["cn"]), ("hero_y", "游戏英雄乙"))
        self.assertEqual(self.cat.pool_source, "game")
        adv = advisor.analyze(self.cat, state(hero="npc_dota_hero_x"))
        self.assertEqual(adv["pool_souvenirs"], {"main": [{"name": "item_relic_a", "cn": "纪念品甲", "pick": None}],
                                                 "flex": [{"name": "item_relic_b", "cn": "纪念品乙", "pick": None}]})

    def test_mode_items_from_game_pools_without_tujian(self):
        cat = advisor.Catalog(game_rules_data(), None)
        self.assertIn("item_bracer", cat.mode_items)  # 池内古董配方树里的配件
        self.assertIn("item_force_staff", cat.mode_items)  # 限时特惠
        self.assertNotIn("item_old", cat.mode_items)

    def test_watch_lists_target_without_progress(self):
        adv = advisor.analyze(self.cat, state("item_a", hero="npc_dota_hero_x", gold=300), watch=["item_vambrace", "item_d"])
        w = {e["name"]: e for e in adv["watch"]}
        self.assertEqual(list(w), ["item_vambrace", "item_d"])
        v = w["item_vambrace"]
        self.assertEqual((v["state"], v["progress"]), ("missing", 0.0))
        self.assertEqual(v["missing_groups"], [{"name": "item_bracer", "cn": "护腕", "cost": 505, "count": 2}])
        self.assertTrue(v["unlikely"])  # 300 金买不起 505 的护腕
        # 购物清单先考虑关注的物品：不关注时 乙 能补完 丙 排第一，关注 臂甲 后 护腕 排第一
        plain = advisor.analyze(self.cat, state("item_a", hero="npc_dota_hero_x", gold=600))
        self.assertEqual(plain["shopping"][0]["name"], "item_b")
        self.assertNotIn("item_bracer", self.names(plain["shopping"]))
        adv2 = advisor.analyze(self.cat, state("item_a", hero="npc_dota_hero_x", gold=600), watch=["item_vambrace"])
        self.assertFalse(adv2["watch"][0]["unlikely"])
        self.assertEqual(adv2["shopping"][0]["name"], "item_bracer")
        self.assertEqual(adv2["shopping"][0]["count"], 2)
        self.assertTrue(adv2["shopping"][0]["targets"][0]["watched"])

    def test_watched_owned_and_ready_states(self):
        adv = advisor.analyze(self.cat, state("item_d", "item_bracer", "item_bracer", hero="npc_dota_hero_x"),
                              watch=["item_d", "item_vambrace"])
        w = {e["name"]: e for e in adv["watch"]}
        self.assertTrue(w["item_d"]["owned"])
        self.assertEqual(w["item_vambrace"]["state"], "ready")
        self.assertTrue(next(e for e in adv["ready"] if e["name"] == "item_vambrace")["watched"])

    def test_limited_offers(self):
        adv = advisor.analyze(self.cat, state(hero="npc_dota_hero_x", gold=1000))
        rows = {r["name"]: r for r in adv["limited"]["items"]}
        boots = rows["item_force_boots"]  # 本英雄刷出的是升级版
        self.assertEqual((boots["base"], boots["price"], boots["sale"]), ("item_force_staff", 4800, 3840))
        self.assertEqual(rows["item_e"]["sale"], 320)
        self.assertEqual(adv["limited"]["cap"], 1500)
        self.assertTrue(rows["item_e"]["eligible"])  # 只从低于 1500 的里出
        self.assertFalse(boots["eligible"])
        # 都超出时不限
        adv2 = advisor.analyze(self.cat, state(hero="npc_dota_hero_x", gold=100))
        self.assertTrue(all(r["eligible"] for r in adv2["limited"]["items"]))
        # 别的英雄看到的是原版
        adv3 = advisor.analyze(self.cat, state(hero="npc_dota_hero_y", gold=1000))
        self.assertIn("item_force_staff", [r["name"] for r in adv3["limited"]["items"]])
        self.assertEqual(adv3["shop_weights"]["antique_completable"], 8.0)


if __name__ == "__main__":
    unittest.main()
