"""悬浮图标的内容整理逻辑（compose）。不创建窗口。"""
import unittest

from midway import advisor
from midway.floater import compose
from tests.test_advisor import GAMEDATA, TUJIAN, game_rules_data, state


def text_of(lines):
    return ["".join(seg[0] for seg in line) for line in lines]


class ComposeTest(unittest.TestCase):
    def setUp(self):
        self.cat = advisor.Catalog(GAMEDATA, TUJIAN)

    def adv(self, *items, hero="npc_dota_hero_x", gold=None, mode="gsi", connected=True, notes=()):
        a = advisor.analyze(self.cat, state(*items, hero=hero, gold=gold))
        a["status"] = {"mode": mode, "connected": connected, "notes": list(notes)}
        return a

    def test_waiting_for_data(self):
        a = self.adv(hero=None, connected=False, notes=["还没收到游戏数据：请确认启动选项"])
        v = compose(a)
        self.assertEqual(v["state"], "wait")
        self.assertEqual(v["badge"], 0)
        self.assertEqual(v["header"], "迷乱奇境助手")
        lines = text_of(v["lines"])
        self.assertEqual(lines[0], "还没收到游戏数据：请确认启动选项")
        self.assertIn("手动模式", lines[-1])

    def test_craftable_badge_and_lines(self):
        v = compose(self.adv("item_a", "item_b", "item_e", gold=1000))
        self.assertEqual(v["state"], "live")
        self.assertEqual(v["badge"], 2)
        self.assertEqual(set(v["craft_names"]), {"item_c", "item_d"})
        self.assertEqual(v["header"], "测试英雄")
        self.assertEqual(v["gold_text"], "1,000 金")
        lines = text_of(v["lines"])
        self.assertEqual(lines[0], "现在就能合成")
        d_line = next(line for line in lines if "丁古董" in line)
        self.assertIn("卷轴 150", d_line)
        self.assertIn("钱够", d_line)
        self.assertIn("（分 2 步）", d_line)

    def test_near_and_shop_lines(self):
        v = compose(self.adv("item_a", gold=100))
        lines = text_of(v["lines"])
        self.assertIn("差一点就能合成", lines)
        self.assertTrue(any(line.startswith("• 丙") and "缺 乙 200" in line for line in lines))
        shop = next(line for line in lines if line.startswith("• 乙"))
        self.assertIn("差 100", shop)
        self.assertIn("→ 丙", shop)
        self.assertEqual(v["badge"], 0)

    def test_shop_item_that_only_advances_shows_target(self):
        # 只有 甲：丁古董 还缺 乙、戊 两件，单买 戊 只能「推进」丁古董
        v = compose(self.adv("item_a", gold=5000))
        lines = text_of(v["lines"])
        shop = next(line for line in lines if line.startswith("• 戊"))
        self.assertIn("推进 丁古董", shop)
        self.assertNotIn("→", shop)

    def test_owned_antique_not_counted(self):
        v = compose(self.adv("item_d", "item_a", "item_b", gold=0))
        self.assertNotIn("item_d", v["craft_names"])
        self.assertFalse(any("丁古董" in line for line in text_of(v["lines"])))

    def test_manual_mode_without_hero(self):
        v = compose(self.adv("item_bracer", "item_bracer", hero=None, mode="manual", connected=False))
        self.assertEqual(v["state"], "manual")
        self.assertEqual(v["header"], "手动模式")
        self.assertIn("item_vambrace", v["craft_names"])

    def test_achievement_tags_and_progress_line(self):
        a = self.adv("item_a", "item_b", "item_e", gold=1000)
        for e in a["craftable"]:
            e["ach_new"] = e["name"] == "item_d"
        a["progress"] = {"antiques": {"count": 3, "target": 22, "complete": False}}
        lines = text_of(compose(a)["lines"])
        self.assertTrue(any(line.startswith("• 丁古董 成就+1") for line in lines), lines)
        self.assertFalse(any(line.startswith("• 丙 成就+1") for line in lines))
        self.assertTrue(any(line.startswith("成就：打造古董 3/22") for line in lines))
        a["progress"]["antiques"]["complete"] = True
        self.assertFalse(any(line.startswith("成就：") for line in text_of(compose(a)["lines"])))

    def test_same_input_same_view(self):
        a = self.adv("item_a", gold=100)
        self.assertEqual(compose(a), compose(a))


class ComposeGameRulesTest(unittest.TestCase):
    """古董要等商店刷出、关注、缺件合并、穿透和快捷键提示。"""

    def setUp(self):
        self.cat = advisor.Catalog(game_rules_data(), TUJIAN)

    def adv(self, *items, gold=None, watch=(), settings=None):
        a = advisor.analyze(self.cat, state(*items, hero="npc_dota_hero_x", gold=gold), watch=watch)
        a["status"] = {"mode": "gsi", "connected": True, "notes": []}
        if settings is not None:
            a["settings"] = settings
        return a

    def test_ready_antique_has_own_section_and_gold_badge(self):
        v = compose(self.adv("item_c", "item_e", gold=1000))  # 丁古董 配件齐了，丙 已经有了
        lines = text_of(v["lines"])
        self.assertNotIn("现在就能合成", lines)
        self.assertIn("配件已齐，等商店刷出", lines)
        self.assertTrue(any(line.startswith("• 丁古董") for line in lines))
        self.assertTrue(any("权重 ×8" in line for line in lines))
        self.assertEqual((v["badge"], v["badge_kind"]), (1, "ready"))
        self.assertEqual(v["ready_names"], ["item_d"])
        self.assertEqual(v["craft_names"], [])

    def test_craftable_badge_wins_over_ready(self):
        v = compose(self.adv("item_a", "item_b", "item_e", gold=1000))
        self.assertEqual(v["badge_kind"], "craft")
        self.assertEqual(v["badge"], 1)  # 丙 能从物品栏合成；丁古董（先合 丙）另算
        self.assertEqual((v["craft_names"], v["ready_names"]), (["item_c"], ["item_d"]))

    def test_intermediate_offer_noted(self):
        lines = text_of(compose(self.adv("item_bracer", "item_bracer", "item_reaver"))["lines"])
        apex = next(line for line in lines if line.startswith("• 极"))
        self.assertIn("要先刷出 臂甲", apex)

    def test_shop_seen_line_under_watch(self):
        a = self.adv("item_a", gold=300, watch=["item_vambrace"])
        a["shop_seen"] = [{"name": "item_bracer", "cn": "护腕", "kind": "part", "under": "丙", "targets": ["臂甲"]},
                          {"name": "item_vambrace", "cn": "臂甲", "kind": "watch", "under": "限时特惠", "targets": []}]
        v = compose(a)
        line = next(seg for seg in v["lines"] if seg and seg[0][0] == "商店里能买：")
        self.assertEqual("".join(s[0] for s in line), "商店里能买：护腕（在丙下面）、臂甲（限时特惠）")
        self.assertIn(("护腕", "name", "item_bracer"), line)  # 物品名带图标
        self.assertFalse(any(seg and seg[0][0] == "商店里能买：" for seg in compose(self.adv("item_a"))["lines"]))

    def test_watch_section_first_and_not_repeated(self):
        v = compose(self.adv("item_a", gold=300, watch=["item_vambrace", "item_d"]))
        lines = text_of(v["lines"])
        self.assertEqual(lines[0], "关注")
        self.assertTrue(lines[1].startswith("★ 臂甲 0%  缺 护腕×2 1,010"), lines[1])
        self.assertIn("钱不够买缺件", lines[1])
        self.assertTrue(lines[2].startswith("★ 丁古董"))
        near_idx = lines.index("差一点就能合成")
        self.assertFalse(any("丁古董" in line for line in lines[near_idx:near_idx + 4]))

    def test_missing_groups_summary(self):
        a = self.adv("item_reaver")
        e = {"cn": "极", "name": "item_apex", "remaining": 4010, "progress": 0.4,
             "missing_groups": [{"name": "item_bracer", "cn": "护腕", "cost": 505, "count": 2},
                                {"name": "item_x", "cn": "某物", "cost": 10, "count": 1}]}
        a["near"] = [e]
        line = next(t for t in text_of(compose(a)["lines"]) if t.startswith("• 极"))
        self.assertIn("缺 护腕×2、某物 共 4,010", line)
        e["missing_groups"].append({"name": "item_y", "cn": "另一件", "cost": 5, "count": 1})
        line = next(t for t in text_of(compose(a)["lines"]) if t.startswith("• 极"))
        self.assertIn("缺 4 件，共 4,010", line)

    def test_click_through_and_hotkey_notes(self):
        keys = {"click_through": {"keys": "Ctrl+Alt+F11", "label": "面板鼠标穿透", "ok": True},
                "toggle": {"keys": "Ctrl+Alt+F9", "label": "展开/收起面板", "ok": False}}
        lines = text_of(compose(self.adv(settings={"click_through": True, "hotkeys": keys}))["lines"])
        self.assertTrue(lines[0].startswith("鼠标穿透中"))
        self.assertIn("Ctrl+Alt+F11", lines[0])
        self.assertTrue(any("快捷键 Ctrl+Alt+F9 被占用" in line for line in lines))
        lines = text_of(compose(self.adv(settings={"click_through": False, "hotkeys": {}}))["lines"])
        self.assertFalse(any(line.startswith(("鼠标穿透中", "快捷键")) for line in lines))


if __name__ == "__main__":
    unittest.main()
