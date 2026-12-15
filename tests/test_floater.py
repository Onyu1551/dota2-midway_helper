"""悬浮图标的内容整理逻辑（compose）和缩放计算。ScaleHotUpdateTest 会真的建一个悬浮窗（没有 Tk 时跳过）。"""
import unittest
from unittest import mock

from midway import advisor, config, floater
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


class ScaleMetricsTest(unittest.TestCase):
    """系统 DPI 缩放 × 悬浮窗大小：字、图标、面板、卡片、圆标一起等比变。"""

    def test_default_base_sizes(self):
        m = floater.metrics(1.0, 1.0)
        self.assertEqual((m["icon"], m["panel_w"], m["tip_w"], m["item_icon"], m["tip_icon"]), (56, 440, 360, 22, 44))
        # 11 磅正文、12 磅标题：100% 系统缩放下 15、16 像素
        self.assertEqual((m["fonts"]["body"], m["fonts"]["head"]), (-15, -16))
        self.assertEqual(floater.MAX_PANEL_RATIO, 0.78)

    def test_user_scales(self):
        cases = {  # 悬浮窗大小: (圆标, 面板宽, 卡片宽, 物品图标, 卡片图标, 正文像素, 标题像素)
            0.8: (45, 352, 288, 18, 35, 12, 13),
            1.0: (56, 440, 360, 22, 44, 15, 16),
            1.35: (76, 594, 486, 30, 59, 20, 22),
        }
        for s, want in cases.items():
            m = floater.metrics(1.0, s)
            got = (m["icon"], m["panel_w"], m["tip_w"], m["item_icon"], m["tip_icon"],
                   -m["fonts"]["body"], -m["fonts"]["head"])
            self.assertEqual(got, want, s)

    def test_dpi_150_matches_tk_points(self):
        # 4K 150%：Tk 把 11 磅换算成 22 像素，负数像素字号给出同样的大小，框也正好是 1.5 倍
        m = floater.metrics(1.5, 1.0)
        self.assertEqual((m["fonts"]["body"], m["fonts"]["head"]), (-22, -24))
        self.assertEqual((m["icon"], m["panel_w"], m["tip_w"], m["item_icon"]), (84, 660, 540, 33))
        m = floater.metrics(1.5, 1.35)
        self.assertEqual((m["icon"], m["panel_w"], m["fonts"]["body"]), (113, 891, -30))

    def test_proportional_everywhere(self):
        base = floater.metrics(1.0, 1.0)
        for dpi in (1.0, 1.25, 1.5, 2.0):
            for s in (0.8, 0.85, 1.0, 1.2, 1.35, 1.5):
                m = floater.metrics(dpi, s)
                k = dpi * s
                for key in ("icon", "panel_w", "tip_w", "item_icon", "tip_icon"):
                    self.assertLessEqual(abs(m[key] - base[key] * k), 0.5 + 1e-9, (dpi, s, key))
                for key, pt in floater.FONT_PT.items():
                    self.assertLessEqual(abs(-m["fonts"][key] - pt * 4 / 3 * k), 0.5 + 1e-9, (dpi, s, key))
                # 字和面板宽的比例不随倍率漂移（取整误差以内）
                ratio = -m["fonts"]["body"] / m["panel_w"]
                self.assertAlmostEqual(ratio, 15 / 440, delta=0.0035)

    def test_rescaled_position_keeps_center_and_clamps(self):
        area = (0, 0, 1920, 1040)

        def area_of(x, y):
            return area

        self.assertEqual(floater.rescaled_position((1000, 500), 56, 76, area_of, (1920, 1080)), (990, 490))
        self.assertEqual(floater.rescaled_position((1000, 500), 76, 56, area_of, (1920, 1080)), (1010, 510))
        # 贴着右下角放大：整个圆标仍在工作区里
        self.assertEqual(floater.rescaled_position((1864, 984), 56, 84, area_of, (1920, 1080)), (1836, 956))
        # 贴着左上角（副屏在左边，负坐标）
        self.assertEqual(floater.rescaled_position((-1920, 0), 45, 76, lambda x, y: (-1920, 0, 0, 1080),
                                                   (1920, 1080)), (-1920, 0))
        # 拿不到工作区：按主屏
        self.assertEqual(floater.rescaled_position((1900, 1060), 56, 84, lambda x, y: None, (1920, 1080)),
                         (1836, 996))


class _FakeIcons:
    def __init__(self):
        self.heights = []

    def png(self, name, h):
        self.heights.append(h)
        return None


class _FakeApp:
    version = 0

    def __init__(self, scale):
        self.cat = advisor.Catalog(GAMEDATA, TUJIAN)
        self.cfg = {"floater": {"float_scale": scale, "x": 300, "y": 300}}
        self.icons = _FakeIcons()
        self.settings_calls = []

    def advice(self):
        a = advisor.analyze(self.cat, state("item_a", "item_b", "item_e", hero="npc_dota_hero_x", gold=12345))
        a["status"] = {"mode": "gsi", "connected": True, "notes": []}
        return a

    def set_settings(self, data):
        self.settings_calls.append(data)
        self.cfg["floater"] = dict(self.cfg["floater"], **data)
        return {"ok": True}


class ScaleHotUpdateTest(unittest.TestCase):
    """改悬浮窗大小不用重启：字号、图标缓存、圆标、面板和卡片立刻按新倍率重算。"""

    def make(self, scale):
        import tkinter as tk
        app = _FakeApp(scale)
        try:
            fl = floater.Floater(app, open_details=lambda: None, cfg=app.cfg, use_hotkeys=False, log=lambda *a: None)
        except tk.TclError as e:
            self.skipTest(f"没有可用的 Tk 显示：{e}")
        self.addCleanup(fl.root.destroy)
        return app, fl

    def check_sizes(self, fl, app, s):
        m = floater.metrics(fl.dpi_scale, s)
        self.assertEqual(fl.user_scale, s)
        self.assertAlmostEqual(fl.scale, fl.dpi_scale * s)
        for key, f in fl._fonts.items():
            self.assertEqual(f.cget("size"), m["fonts"][key], key)
        self.assertEqual(int(fl.cv.cget("width")), m["icon"])
        self.assertEqual(int(fl.cv.cget("height")), m["icon"])
        left, top, right, bottom = fl._area()
        self.assertEqual(fl._panel_w_px(), min(m["panel_w"], right - left))
        self.assertEqual(fl._tip_w_px(), min(m["tip_w"], right - left))
        fl.root.update()
        self.assertEqual(fl.panel.winfo_width(), min(m["panel_w"], right - left))
        self.assertEqual(app.icons.heights[-1], m["item_icon"])  # 物品图标按新尺寸重新生成
        x, y = fl._pos
        self.assertTrue(left <= x and x + m["icon"] <= right and top <= y and y + m["icon"] <= bottom, fl._pos)
        self.assertLessEqual(fl._panel_h, int((bottom - top) * floater.MAX_PANEL_RATIO))

    def test_hot_update_between_scales(self):
        app, fl = self.make(1.0)
        fl.refresh(force=True)
        fl.toggle()
        self.check_sizes(fl, app, 1.0)
        for s in (0.8, 1.35, 1.0):
            n = len(app.icons.heights)
            self.assertTrue(fl.set_scale(s))
            self.assertGreater(len(app.icons.heights), n)  # 缓存清空后重新取图标
            self.check_sizes(fl, app, s)
        self.assertFalse(fl.set_scale(1.0))  # 没变不重排
        self.assertFalse(fl.set_scale("bad"))
        fl.set_scale(9)  # 超出范围按边界
        self.assertEqual(fl.user_scale, config.FLOAT_SCALE_MAX)

    def test_starts_with_saved_scale_and_follows_config(self):
        app, fl = self.make(1.35)
        self.assertEqual(fl.user_scale, 1.35)
        fl.refresh(force=True)
        fl.toggle()
        self.check_sizes(fl, app, 1.35)
        app.cfg["floater"] = dict(app.cfg["floater"], float_scale=0.8)  # 详情页拖了滑块
        with mock.patch.object(fl, "_sync_marks"), mock.patch.object(fl.root, "after"):
            fl._tick()
        self.check_sizes(fl, app, 0.8)

    def test_icon_stays_in_work_area_when_growing_at_edge(self):
        app, fl = self.make(0.8)
        left, top, right, bottom = fl._area()
        fl._pos = (right - fl.px(floater.ICON), bottom - fl.px(floater.ICON))
        fl._follow = False
        fl.refresh(force=True)
        fl.toggle()
        fl.set_scale(1.5)
        self.check_sizes(fl, app, 1.5)
        self.assertEqual(fl._pos, (right - fl.px(floater.ICON), bottom - fl.px(floater.ICON)))

    def test_ctrl_wheel_steps_and_saves(self):
        app, fl = self.make(1.0)
        fl._wheel_scale(mock.Mock(delta=120))
        self.assertEqual(fl.user_scale, 1.05)
        self.assertEqual(app.settings_calls[-1], {"float_scale": 1.05})
        for _ in range(3):
            fl._wheel_scale(mock.Mock(delta=-120))
        self.assertEqual(fl.user_scale, 0.9)
        for _ in range(5):
            fl._wheel_scale(mock.Mock(delta=-120))
        self.assertEqual(fl.user_scale, config.FLOAT_SCALE_MIN)
        n = len(app.settings_calls)
        fl._wheel_scale(mock.Mock(delta=-120))  # 到底了：不再保存
        self.assertEqual(len(app.settings_calls), n)


if __name__ == "__main__":
    unittest.main()
