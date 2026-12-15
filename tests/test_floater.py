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
        self.assertEqual((m["icon"], m["panel_w"], m["tip_w"], m["item_icon"], m["tip_icon"]), (56, 490, 360, 22, 44))
        # 11 磅正文、12 磅标题：100% 系统缩放下 15、16 像素
        self.assertEqual((m["fonts"]["body"], m["fonts"]["head"]), (-15, -16))
        self.assertEqual(floater.MAX_PANEL_RATIO, 0.78)

    def test_user_scales(self):
        cases = {  # 悬浮窗大小: (圆标, 面板宽, 卡片宽, 物品图标, 卡片图标, 正文像素, 标题像素)
            0.8: (45, 392, 288, 18, 35, 12, 13),
            1.0: (56, 490, 360, 22, 44, 15, 16),
            1.35: (76, 662, 486, 30, 59, 20, 22),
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
        self.assertEqual((m["icon"], m["panel_w"], m["tip_w"], m["item_icon"]), (84, 735, 540, 33))
        m = floater.metrics(1.5, 1.35)
        self.assertEqual((m["icon"], m["panel_w"], m["fonts"]["body"]), (113, 992, -30))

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
                self.assertAlmostEqual(ratio, 15 / 490, delta=0.0035)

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


class AdjustPanelTest(unittest.TestCase):
    """面板「调整」按钮和内置调节区：按钮顺序、展开 / 收起、滑块和 −/+/重置实时调节、透明度在真实窗口上生效。"""

    def make(self, scale=1.0, opacity=None):
        import tkinter as tk
        app = _FakeApp(scale)
        if opacity is not None:
            app.cfg["floater"]["float_opacity"] = opacity
        try:
            fl = floater.Floater(app, open_details=lambda: None, cfg=app.cfg, use_hotkeys=False, log=lambda *a: None)
        except tk.TclError as e:
            self.skipTest(f"没有可用的 Tk 显示：{e}")
        self.addCleanup(fl.root.destroy)
        fl.refresh(force=True)
        fl.toggle()
        fl.root.update()
        return app, fl

    def test_head_buttons_order_and_fit(self):
        app, fl = self.make()
        fl._view["header"] = "天穹守望者 Lv30"  # 最长的英雄名之一
        fl._view["gold_text"] = "99,999 金"
        fl._render_panel()
        for s in (0.8, 0.85, 1.0, 1.15, 1.35, 1.5):
            fl.set_scale(s)
            fl.root.update()
            btns = sorted(fl._head_btns, key=lambda b: b.winfo_rootx())
            self.assertEqual([b.cget("text") for b in btns], ["穿透", "详情", "调整", "收起", "退出"], s)
            self.assertIs(btns[2], fl.b_adjust)
            # 五个按钮完整排在一行：同一高度，互不重叠，都在面板里面
            inner_right = fl.panel.winfo_rootx() + fl.panel.winfo_width() - 2
            self.assertEqual(len({b.winfo_rooty() for b in btns}), 1, s)
            for a, b in zip(btns, btns[1:]):
                self.assertLessEqual(a.winfo_rootx() + a.winfo_width(), b.winfo_rootx(), s)
            for b in btns:
                self.assertEqual(b.winfo_width(), b.winfo_reqwidth(), (s, b.cget("text")))
                self.assertLessEqual(b.winfo_rootx() + b.winfo_width(), inner_right, (s, b.cget("text")))
            # 最长的英雄名 + 金钱也不被挤
            self.assertLessEqual(fl.head_bar.winfo_reqwidth(), fl.panel.winfo_width() - 4, s)
            self.assertEqual(fl.l_hero.winfo_width(), fl.l_hero.winfo_reqwidth(), s)

    def test_toggle_adjust_expands_and_highlights(self):
        app, fl = self.make()
        self.assertFalse(fl.adjust_open)
        self.assertFalse(fl.adj.winfo_ismapped())
        h0 = fl._panel_h
        normal_fg = fl.b_adjust.cget("fg")
        fl.b_adjust.event_generate("<ButtonRelease-1>")  # 点「调整」
        fl.root.update()
        self.assertTrue(fl.adjust_open)
        self.assertTrue(fl.adj.winfo_ismapped())
        self.assertGreater(fl._panel_h, h0)  # 面板高度立刻加上调节区
        self.assertEqual(fl.panel.winfo_height(), fl._panel_h)
        self.assertEqual(fl.b_adjust.cget("fg"), floater.C["note_fg"])  # 亮金字
        self.assertEqual(fl.b_adjust.cget("highlightbackground"), floater.C["btn_on_line"])  # 暗金边框
        fl.b_adjust.event_generate("<Leave>")  # 鼠标移开也保持高亮
        self.assertEqual(fl.b_adjust.cget("fg"), floater.C["note_fg"])
        # 调节区在标题栏分隔线下面、正文上面
        self.assertLess(fl.head_bar.winfo_rooty(), fl.adj.winfo_rooty())
        self.assertLess(fl.adj.winfo_rooty(), fl.txt.winfo_rooty())
        self.assertEqual([r["val"].cget("text") for r in fl._adj.values()], ["100%", "100%"])
        _, top, _, bottom = fl._area()
        self.assertLessEqual(fl.panel.winfo_rooty() + fl._panel_h, bottom)
        self.assertGreaterEqual(fl.panel.winfo_rooty(), top)
        fl.toggle_adjust()
        fl.root.update()
        self.assertFalse(fl.adjust_open)
        self.assertFalse(fl.adj.winfo_ismapped())
        self.assertEqual(fl._panel_h, h0)
        self.assertEqual(fl.b_adjust.cget("fg"), normal_fg)

    def test_adjust_area_scales_with_float_scale(self):
        app, fl = self.make()
        fl.toggle_adjust(True)
        fl.root.update()
        w1, h1 = fl.adj_body.winfo_reqwidth(), fl.adj_body.winfo_reqheight()
        r1 = int(fl._adj["scale"]["slider"].cv.cget("height"))
        fl.set_scale(1.5)
        fl.root.update()
        self.assertTrue(fl.adj.winfo_ismapped())
        self.assertAlmostEqual(fl.adj_body.winfo_reqheight() / h1, 1.5, delta=0.12)
        self.assertAlmostEqual(fl.adj_body.winfo_reqwidth() / w1, 1.5, delta=0.12)
        self.assertEqual(int(fl._adj["scale"]["slider"].cv.cget("height")), fl.px(20))
        self.assertGreater(int(fl._adj["scale"]["slider"].cv.cget("height")), r1)
        self.assertEqual(fl._adj["scale"]["val"].cget("text"), "150%")
        self.assertLessEqual(fl.adj_body.winfo_reqwidth(), fl.panel.winfo_width())

    def test_buttons_and_reset_adjust_live(self):
        app, fl = self.make()
        fl.toggle_adjust(True)
        fl.root.update()
        row = fl._adj["opacity"]
        row["minus"].event_generate("<ButtonRelease-1>")
        self.assertEqual(fl.opacity, 0.95)
        self.assertEqual(app.settings_calls[-1], {"float_opacity": 0.95})
        self.assertEqual(app.cfg["floater"]["float_opacity"], 0.95)
        self.assertEqual(row["val"].cget("text"), "95%")
        for _ in range(20):
            row["minus"].event_generate("<ButtonRelease-1>")
        self.assertEqual(fl.opacity, config.FLOAT_OPACITY_MIN)
        row["plus"].event_generate("<ButtonRelease-1>")
        self.assertEqual(fl.opacity, 0.45)
        row["reset"].event_generate("<ButtonRelease-1>")
        self.assertEqual(fl.opacity, 1.0)
        n = len(app.settings_calls)
        row["plus"].event_generate("<ButtonRelease-1>")  # 已经 100%：不再保存
        self.assertEqual(len(app.settings_calls), n)
        size = fl._adj["scale"]
        size["plus"].event_generate("<ButtonRelease-1>")
        self.assertEqual(fl.user_scale, 1.05)
        self.assertEqual(app.settings_calls[-1], {"float_scale": 1.05})
        self.assertEqual(int(fl.cv.cget("width")), floater.metrics(fl.dpi_scale, 1.05)["icon"])  # 热缩放
        size["reset"].event_generate("<ButtonRelease-1>")
        self.assertEqual(fl.user_scale, 1.0)

    def test_slider_click_and_drag_without_moving_panel(self):
        app, fl = self.make()
        fl.toggle_adjust(True)
        fl.root.update()
        sl = fl._adj["opacity"]["slider"]
        cv = sl.cv
        x0, x1 = sl._span(cv.winfo_width())
        pos, ppos = fl._pos, (fl.panel.winfo_rootx(), fl.panel.winfo_rooty())
        ry = cv.winfo_rooty() + 3
        # 点轨道最左端：跳到 40%；拖到中间：70%；拖过头：100%
        cv.event_generate("<ButtonPress-1>", x=int(x0), y=3, rootx=cv.winfo_rootx() + int(x0), rooty=ry)
        self.assertEqual(fl.opacity, 0.4)
        mid = cv.winfo_rootx() + (x0 + x1) / 2
        cv.event_generate("<B1-Motion>", x=int((x0 + x1) / 2), y=3, rootx=int(round(mid)), rooty=ry)
        self.assertEqual(fl.opacity, 0.7)
        self.assertEqual(fl._adj["opacity"]["val"].cget("text"), "70%")
        cv.event_generate("<B1-Motion>", x=cv.winfo_width() + 50, y=3, rootx=cv.winfo_rootx() + cv.winfo_width() + 50,
                          rooty=ry)
        cv.event_generate("<ButtonRelease-1>", x=cv.winfo_width() + 50, y=3,
                          rootx=cv.winfo_rootx() + cv.winfo_width() + 50, rooty=ry)
        self.assertEqual(fl.opacity, 1.0)
        self.assertEqual(app.cfg["floater"]["float_opacity"], 1.0)
        fl.root.update()
        self.assertIsNone(fl._drag)  # 拖滑块不会开始拖面板
        self.assertEqual(fl._pos, pos)
        self.assertEqual((fl.panel.winfo_rootx(), fl.panel.winfo_rooty()), ppos)
        # 大小滑块：按按下那一刻的位置换算，面板跟着变宽也不乱跳
        ss = fl._adj["scale"]["slider"]
        w = ss.cv.winfo_width()
        sx0, sx1 = ss._span(w)
        rx = ss.cv.winfo_rootx()
        ss.cv.event_generate("<ButtonPress-1>", x=int(sx1), y=3, rootx=rx + int(sx1), rooty=ry)
        self.assertEqual(fl.user_scale, 1.5)
        target = rx + sx0 + (sx1 - sx0) * (1.2 - 0.8) / 0.7
        ss.cv.event_generate("<B1-Motion>", x=0, y=3, rootx=int(round(target)), rooty=ry)
        self.assertEqual(fl.user_scale, 1.2)
        ss.cv.event_generate("<ButtonRelease-1>", x=0, y=3, rootx=int(round(target)), rooty=ry)
        self.assertEqual(fl.user_scale, 1.2)
        self.assertEqual(app.cfg["floater"]["float_scale"], 1.2)
        self.assertIsNone(fl._drag)

    def test_slider_value_mapping(self):
        sl = floater.GoldSlider.__new__(floater.GoldSlider)
        sl.lo, sl.hi, sl.step, sl.r = 0.4, 1.0, 0.05, 6
        x0, x1 = sl._span(207)
        self.assertEqual(sl.value_at(x0 - 30, 207), 0.4)
        self.assertEqual(sl.value_at(x1 + 30, 207), 1.0)
        self.assertEqual(sl.value_at((x0 + x1) / 2, 207), 0.7)
        self.assertEqual(sl.snap(0.62), 0.6)
        self.assertEqual(sl.snap(0.63), 0.65)

    def test_opacity_follows_config_and_starts_saved(self):
        app, fl = self.make(opacity=0.6)
        self.assertEqual(fl.opacity, 0.6)
        app.cfg["floater"] = dict(app.cfg["floater"], float_opacity=0.85)  # 详情页拖了滑块
        with mock.patch.object(fl, "_sync_marks"), mock.patch.object(fl.root, "after"):
            fl._tick()
        self.assertEqual(fl.opacity, 0.85)
        self.assertEqual(fl._adj["opacity"]["val"].cget("text"), "85%")
        self.assertFalse(fl.set_opacity(0.85))
        self.assertFalse(fl.set_opacity("bad"))
        self.assertTrue(fl.set_opacity(0.1))  # 超出范围按边界
        self.assertEqual(fl.opacity, config.FLOAT_OPACITY_MIN)

    @unittest.skipUnless(floater.overlay.IS_WIN, "只在 Windows 上有分层窗口")
    def test_windows_layered_alpha_icon_colorkey_and_click_through(self):
        import ctypes
        from ctypes import wintypes
        get = ctypes.windll.user32.GetLayeredWindowAttributes
        get.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.COLORREF), ctypes.POINTER(ctypes.c_ubyte),
                        ctypes.POINTER(wintypes.DWORD)]

        def attrs(hwnd):
            k, a, f = wintypes.COLORREF(), ctypes.c_ubyte(), wintypes.DWORD()
            self.assertTrue(get(hwnd, ctypes.byref(k), ctypes.byref(a), ctypes.byref(f)))
            return k.value, a.value, f.value

        ov = floater.overlay
        app, fl = self.make(opacity=0.7)
        a70 = int(round(0.7 * 255))
        # 圆标：颜色键 #ff00fe 和 alpha 一起设，四角继续抠成透明
        self.assertEqual(attrs(fl.icon_hwnd), (0x00fe00ff, a70, ov.LWA_COLORKEY | ov.LWA_ALPHA))
        self.assertEqual(attrs(fl.panel_hwnd), (0, a70, ov.LWA_ALPHA))
        # 开、关鼠标穿透：面板仍然是 70%
        fl.set_click_through(True)
        self.assertEqual(attrs(fl.panel_hwnd)[1:], (a70, ov.LWA_ALPHA))
        fl.set_click_through(False)
        self.assertEqual(attrs(fl.panel_hwnd)[1:], (a70, ov.LWA_ALPHA))
        fl.set_click_through(True)
        fl.set_opacity(0.5)  # 穿透开着时调透明度：穿透保持
        ex = ov._user32.GetWindowLongPtrW(fl.panel_hwnd, ov.GWL_EXSTYLE)
        self.assertTrue(ex & ov.WS_EX_TRANSPARENT)
        self.assertEqual(attrs(fl.panel_hwnd)[1], int(round(0.5 * 255)))
        self.assertEqual(attrs(fl.icon_hwnd), (0x00fe00ff, int(round(0.5 * 255)), ov.LWA_COLORKEY | ov.LWA_ALPHA))
        # 收起再展开面板、隐藏再显示：不透明度不丢
        fl.toggle()
        fl.toggle()
        fl._hidden_user = True
        fl._apply_visibility()
        fl._hidden_user = False
        fl._apply_visibility()
        self.assertEqual(attrs(fl.panel_hwnd)[1], int(round(0.5 * 255)))
        self.assertEqual(attrs(fl.icon_hwnd)[1:], (int(round(0.5 * 255)), ov.LWA_COLORKEY | ov.LWA_ALPHA))
        # 数值卡片也跟着
        fl._render_tip("item_a")
        fl._place_tip(fl.panel.winfo_rooty() + 10)
        self.assertEqual(attrs(fl.tip_hwnd)[1], int(round(0.5 * 255)))

    @unittest.skipUnless(floater.overlay.IS_WIN, "只在 Windows 上有分层窗口")
    def test_windows_shop_marks_and_badges_stay_opaque(self):
        import ctypes
        from ctypes import wintypes
        get = ctypes.windll.user32.GetLayeredWindowAttributes
        get.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.COLORREF), ctypes.POINTER(ctypes.c_ubyte),
                        ctypes.POINTER(wintypes.DWORD)]
        ov = floater.overlay
        app, fl = self.make(opacity=0.5)
        marks = floater.ShopMarks(fl.root, pool=1)
        badges = floater.SouvenirBadges(fl.root, fl.font_family, pool=1)
        fl.set_opacity(0.4)
        k, a, f = wintypes.COLORREF(), ctypes.c_ubyte(), wintypes.DWORD()
        self.assertTrue(get(ov.root_hwnd(marks.wins[0]["top"]), ctypes.byref(k), ctypes.byref(a), ctypes.byref(f)))
        self.assertEqual((a.value, f.value), (255, ov.LWA_COLORKEY))  # 商店框：只抠颜色键，不透明
        hwnd = ov.root_hwnd(badges.wins[0]["top"])
        ex = ov._user32.GetWindowLongPtrW(hwnd, ov.GWL_EXSTYLE)
        self.assertFalse(ex & ov.WS_EX_LAYERED)  # 角标：普通窗口，完全不透明


class ShopGridTest(unittest.TestCase):
    """「商店选装」图标墙的数据（纯函数）：分组、按通关局选取率排序、角标文字、开局判定。"""

    def adv(self):
        def p(name, cn, price, pct, **kw):
            return dict({"name": name, "cn": cn, "price": price, "watched": False,
                         "pick": None if pct is None else {"win_pct": pct, "scope": "hero"}}, **kw)

        return {
            "hero": {"npc": "npc_x", "cn": "测试", "known_pool": True},
            "pool_antiques": [p("item_a1", "古一", 3000, 4.5), p("item_a2", "古二", 5000, 41, watched=True),
                              p("item_a3", "古三", 6000, 4.5)],
            "pool_owned": [p("item_a4", "古四", 2000, 12, owned=True)],
            "pool_items": [p("item_i1", "成一", 1000, 0), p("item_i2", "成二", 2000, None, owned=True),
                           p("item_i3", "成三", 3000, 20)],
        }

    def test_groups_sorted_by_pick_rate_then_price(self):
        g = floater.shop_grid(self.adv())
        self.assertEqual([x["title"] for x in g["groups"]], ["专属古董", "常规成品"])
        anti, items = (grp["tiles"] for grp in g["groups"])
        # 41% > 12% > 4.5%（同分时贵的在前：古三 6000 > 古一 3000）
        self.assertEqual([t["name"] for t in anti], ["item_a2", "item_a4", "item_a3", "item_a1"])
        self.assertEqual([t["name"] for t in items], ["item_i3", "item_i2", "item_i1"])
        self.assertTrue(anti[1]["owned"])  # 已经拥有的古董也在图标墙里
        self.assertTrue(items[1]["owned"])
        self.assertEqual(g["watched"], 1)

    def test_pick_badge_text(self):
        g = floater.shop_grid(self.adv())
        tiles = {t["name"]: t for grp in g["groups"] for t in grp["tiles"]}
        self.assertEqual((tiles["item_a2"]["pct_text"], tiles["item_a2"]["hot"]), ("41%", True))
        self.assertEqual((tiles["item_i3"]["pct_text"], tiles["item_i3"]["hot"]), ("20%", True))
        self.assertEqual((tiles["item_a4"]["pct_text"], tiles["item_a4"]["hot"]), ("12%", False))
        self.assertEqual(tiles["item_a1"]["pct_text"], "4.5%")
        self.assertEqual(tiles["item_i1"]["pct_text"], "")  # 0%：不叠字
        self.assertEqual(tiles["item_i2"]["pct_text"], "")  # 没有数据：不叠字
        self.assertEqual(floater.pct_text(3.0), "3%")
        self.assertEqual(floater.pct_text(0.7), "0.7%")

    def test_no_hero_or_pool(self):
        self.assertIsNone(floater.shop_grid({"hero": None}))
        self.assertIsNone(floater.shop_grid({"hero": {"known_pool": False}}))
        self.assertIsNone(floater.shop_grid({"hero": {"known_pool": True}}))

    def test_grid_columns(self):
        m = floater.metrics(1.0, 1.0)
        avail = m["panel_w"] - 4 - 22 - 1
        self.assertIn(floater.grid_columns(avail, m["tile_w"], m["tile_gap"]), (6, 7))
        self.assertEqual(floater.grid_columns(10, 58, 5), 1)

    def test_compose_opening_flag(self):
        cat = advisor.Catalog(GAMEDATA, TUJIAN)
        a = advisor.analyze(cat, state(hero="npc_dota_hero_x", gold=600))
        a["status"] = {"mode": "gsi", "connected": True, "notes": []}
        v = compose(a)
        self.assertTrue(v["opening"])
        self.assertEqual([g["title"] for g in v["grid"]["groups"]], ["专属古董", "常规成品"])
        self.assertIn("商店选装", text_of(v["lines"])[-1])
        a2 = advisor.analyze(cat, state(hero="npc_dota_hero_x", gold=600), watch=["item_d"])
        a2["status"] = a["status"]
        self.assertFalse(compose(a2)["opening"])  # 关注了东西：不算开局
        a3 = advisor.analyze(cat, state("item_a", hero="npc_dota_hero_x", gold=600))
        a3["status"] = a["status"]
        self.assertFalse(compose(a3)["opening"])  # 有能推进的路线
        a4 = advisor.analyze(cat, state(hero=None))
        a4["status"] = a["status"]
        self.assertIsNone(compose(a4)["grid"])


class _GridApp(_FakeApp):
    """能切换关注、能换英雄、能给物品加选取率的假 App。"""

    def __init__(self, scale=1.0, items=(), watch=()):
        super().__init__(scale)
        self.items = list(items)
        self.watch = list(watch)
        self.hero = "npc_dota_hero_x"
        self.toggled = []

    def advice(self):
        a = advisor.analyze(self.cat, state(*self.items, hero=self.hero, gold=600), watch=list(self.watch))
        a["status"] = {"mode": "gsi", "connected": True, "notes": []}
        rates = {"item_d": 41.0, "item_apex": 7.5, "item_c": 3.0}
        for key in ("pool_antiques", "pool_owned", "pool_items"):
            a[key] = [dict(p, pick={"win_pct": rates.get(p["name"], 0), "scope": "hero"}) for p in a.get(key) or []]
        return a

    def toggle_watch(self, item):
        self.toggled.append(item)
        if item in self.watch:
            self.watch.remove(item)
            return False
        self.watch.append(item)
        return True


class ShopGridPanelTest(unittest.TestCase):
    """悬浮面板里的图标墙：开局自动展开、有关注时默认收起、手动切换并记住、换英雄重置、点图标收藏、缩放重算。"""

    def make(self, **kw):
        import tkinter as tk
        app = _GridApp(**kw)
        try:
            fl = floater.Floater(app, open_details=lambda: None, cfg=app.cfg, use_hotkeys=False, log=lambda *a: None)
        except tk.TclError as e:
            self.skipTest(f"没有可用的 Tk 显示：{e}")
        self.addCleanup(fl.root.destroy)
        fl.refresh(force=True)
        fl.toggle()
        fl.root.update()
        return app, fl

    def tile(self, fl, name):
        return next(t for t in fl._grid_tiles if t["name"] == name)

    def click(self, fl, name):
        x0, y0, x1, y1 = self.tile(fl, name)["rect"]
        fl.grid_cv.event_generate("<ButtonRelease-1>", x=(x0 + x1) // 2, y=(y0 + y1) // 2)
        fl.root.update()

    def test_opening_auto_expands(self):
        app, fl = self.make()
        self.assertTrue(fl.grid_open())
        self.assertIsNotNone(fl.grid_cv)
        self.assertTrue(fl.grid_cv.winfo_ismapped())
        # 组内按选取率降序：丁古董 41% 在 极 7.5% 前面
        self.assertEqual([t["name"] for t in fl._grid_tiles], ["item_d", "item_apex", "item_c"])
        self.assertEqual(self.tile(fl, "item_d")["pct_text"], "41%")
        self.assertIn("▾ 商店选装", fl.txt.get("1.0", "end"))
        # 图标墙不撑破面板：画布宽度在文字区里面
        self.assertLessEqual(int(fl.grid_cv.cget("width")), fl.txt.winfo_width())

    def test_watched_starts_folded_and_toggles(self):
        app, fl = self.make(watch=["item_d"])
        self.assertFalse(fl.grid_open())
        self.assertIsNone(fl.grid_cv)
        text = fl.txt.get("1.0", "end")
        self.assertIn("▸ 商店选装", text)
        self.assertIn("已收藏 1", text)
        h0 = fl._panel_h
        fl.toggle_grid()  # 点折叠头
        fl.root.update()
        self.assertTrue(fl.grid_open())
        self.assertTrue(fl.grid_cv.winfo_ismapped())
        self.assertGreater(fl._panel_h, h0)
        fl.refresh(force=True)  # 刷新后仍记得手动选择
        self.assertTrue(fl.grid_open())
        fl.toggle_grid()
        self.assertFalse(fl.grid_open())
        fl.refresh(force=True)
        self.assertFalse(fl.grid_open())

    def test_head_click_toggles(self):
        app, fl = self.make(watch=["item_d"])
        idx = fl.txt.search("商店选装", "1.0")
        x, y, w, h = fl.txt.bbox(idx)
        fl.txt.event_generate("<Motion>", x=x + 2, y=y + h // 2)  # Text 的标签绑定按鼠标所在的 current 位置分发
        fl.txt.event_generate("<ButtonRelease-1>", x=x + 2, y=y + h // 2)
        fl.root.update()
        self.assertTrue(fl.grid_open())

    def test_new_hero_resets_fold_state(self):
        app, fl = self.make(watch=["item_d"])
        fl.toggle_grid(True)
        app.hero = None
        fl.refresh(force=True)
        self.assertIsNone(fl._grid_user)
        app.hero, app.watch = "npc_dota_hero_x", []  # 换回一个没关注的英雄：重新自动展开
        fl.refresh(force=True)
        self.assertTrue(fl.grid_open())
        app.watch = ["item_d"]
        fl.refresh(force=True)
        self.assertFalse(fl.grid_open())  # 没手动点过：有关注时默认收起

    def test_click_tile_toggles_watch_and_marks(self):
        app, fl = self.make()
        self.click(fl, "item_d")
        self.assertEqual(app.toggled, ["item_d"])
        self.assertTrue(fl.grid_open())  # 开局点了图标：保持展开，接着挑
        t = self.tile(fl, "item_d")
        self.assertTrue(t["watched"])
        self.assertEqual(fl.grid_cv.itemcget(t["border"], "outline"), floater.C["gold"])
        self.assertEqual(float(fl.grid_cv.itemcget(t["border"], "width")), max(2, fl.px(2)))
        stars = [i for i in fl.grid_cv.find_all() if fl.grid_cv.type(i) == "text"
                 and fl.grid_cv.itemcget(i, "text") == "★"]
        self.assertEqual(len(stars), 1)
        self.assertIn("关注", fl.txt.get("1.0", "end"))  # 「关注」区立刻出现
        self.click(fl, "item_d")  # 再点一次：取消
        self.assertEqual(app.toggled, ["item_d", "item_d"])
        self.assertFalse(self.tile(fl, "item_d")["watched"])
        self.assertNotEqual(fl.grid_cv.itemcget(self.tile(fl, "item_d")["border"], "outline"), floater.C["gold"])

    def test_owned_mark(self):
        app, fl = self.make(items=["item_d"])  # 丁古董已经做好了
        fl.toggle_grid(True)
        fl.root.update()
        t = self.tile(fl, "item_d")
        self.assertTrue(t["owned"])
        self.assertEqual(fl.grid_cv.itemcget(t["border"], "outline"), floater.C["ok"])
        checks = [i for i in fl.grid_cv.find_all() if fl.grid_cv.type(i) == "text"
                  and fl.grid_cv.itemcget(i, "text") == "✓"]
        self.assertEqual(len(checks), 1)

    def test_hover_shows_tip_and_brightens(self):
        app, fl = self.make()
        t = self.tile(fl, "item_apex")
        x0, y0, x1, y1 = t["rect"]
        cv = fl.grid_cv
        cv.event_generate("<Motion>", x=(x0 + x1) // 2, y=(y0 + y1) // 2, rootx=cv.winfo_rootx() + x0 + 3,
                          rooty=cv.winfo_rooty() + y0 + 3)
        fl.root.update()
        self.assertEqual(fl._tip_item, "item_apex")
        self.assertTrue(fl.tip.winfo_viewable())
        self.assertEqual(cv.itemcget(t["border"], "outline"), floater.TILE_HOVER["antique"])
        cv.event_generate("<Leave>")
        self.assertEqual(cv.itemcget(t["border"], "outline"), t["color"])
        self.assertIsNotNone(fl._tip_hide_job)  # 移开后卡片稍后收起
        fl.root.after_cancel(fl._tip_hide_job)
        fl._hide_tip()

    def test_scale_rebuilds_grid_and_icon_cache(self):
        app, fl = self.make()
        for s in (1.0, 1.5, 0.8):
            fl.set_scale(s)
            fl.root.update()
            m = floater.metrics(fl.dpi_scale, s)
            x0, y0, x1, y1 = fl._grid_tiles[0]["rect"]
            self.assertEqual((x1 - x0, y1 - y0), (m["tile_w"], m["tile_h"]), s)
            self.assertIn(m["tile_h"], app.icons.heights)  # 图标按新高度重新生成
            self.assertIn(("item_d", floater.TILE_H), fl._images)
            self.assertLessEqual(int(fl.grid_cv.cget("width")), fl.txt.winfo_width())
            cols = floater.grid_columns(fl._grid_avail(), m["tile_w"], m["tile_gap"])
            self.assertGreaterEqual(cols, 3)


class ShopGridSearchPanelTest(unittest.TestCase):
    """图标墙顶部的搜索栏：输入即过滤、刷新面板不重建输入框、点过滤结果收藏、Esc 退出并恢复不抢焦点。"""

    def make(self, **kw):
        import tkinter as tk
        app = _GridApp(**kw)
        try:
            fl = floater.Floater(app, open_details=lambda: None, cfg=app.cfg, use_hotkeys=False, log=lambda *a: None)
        except tk.TclError as e:
            self.skipTest(f"没有可用的 Tk 显示：{e}")
        self.addCleanup(fl.root.destroy)
        fl.refresh(force=True)
        fl.toggle()
        fl.root.update()
        return app, fl

    def type(self, fl, text):
        fl.search_entry.delete(0, "end")
        fl.search_entry.insert(0, text)
        fl.root.update()

    def names(self, fl):
        return [t["name"] for t in fl._grid_tiles]

    def click(self, fl, name):
        t = next(t for t in fl._grid_tiles if t["name"] == name)
        x0, y0, x1, y1 = t["rect"]
        fl.grid_cv.event_generate("<ButtonRelease-1>", x=(x0 + x1) // 2, y=(y0 + y1) // 2)
        fl.root.update()

    def test_layout_on_top_of_grid(self):
        app, fl = self.make()
        ent, bar = fl.search_entry, fl._search_bar
        self.assertIsNotNone(ent)
        self.assertIn(str(fl.grid_box), fl.txt.window_names())
        # 搜索栏在折叠头下面、图标网格上面，不超出文字区
        head_y = fl.txt.bbox(fl.txt.search("商店选装", "1.0"))[1]
        self.assertGreater(fl.grid_box.winfo_rooty(), fl.txt.winfo_rooty() + head_y)
        self.assertLess(bar.winfo_rooty() + bar.winfo_height(), fl.grid_cv.winfo_rooty() + 1)
        self.assertLessEqual(bar.winfo_width(), fl.txt.winfo_width())
        self.assertEqual(ent.cget("bg"), floater.SEARCH_BG)
        self.assertEqual(int(ent.cget("highlightthickness")), 0)
        self.assertEqual(fl._search_ph.cget("text"), "搜索装备（中/英）…")
        self.assertTrue(fl._search_ph.winfo_ismapped())  # 没字时显示占位提示
        self.assertFalse(fl._search_clear.winfo_ismapped())  # 没字时不显示 ×
        # 字号、高度随悬浮窗大小等比缩放
        h1 = bar.winfo_height()
        fl.set_scale(1.5)
        fl.root.update()
        self.assertIs(fl.search_entry, ent)
        self.assertEqual(str(ent.cget("font")), str(fl.f_body))
        self.assertEqual(fl.f_body.cget("size"), floater.metrics(fl.dpi_scale, 1.5)["fonts"]["body"])
        self.assertGreater(bar.winfo_height(), h1 * 1.3)

    def test_typing_filters_without_rebuilding_entry(self):
        app, fl = self.make()
        ent = fl.search_entry
        self.type(fl, "丁")
        self.assertEqual(self.names(fl), ["item_d"])
        self.assertTrue(fl._search_clear.winfo_ismapped())
        self.assertFalse(fl._search_ph.winfo_ismapped())
        self.type(fl, "APEX")  # 英文名大小写不敏感（测试数据里极没有英文名，按内部名 item_apex 命中）
        self.assertEqual(self.names(fl), ["item_apex"])
        ent.icursor(2)
        fl.refresh(force=True)  # 定时刷新：输入框原地保留，搜索词和光标都在
        fl.root.update()
        self.assertIs(fl.search_entry, ent)
        self.assertTrue(ent.winfo_exists())
        self.assertEqual(ent.get(), "APEX")
        self.assertEqual(ent.index("insert"), 2)
        self.assertEqual(self.names(fl), ["item_apex"])
        self.assertIn("▾ 商店选装", fl.txt.get("1.0", "end"))

    def test_others_group_and_click_to_watch(self):
        app, fl = self.make()
        ent = fl.search_entry
        self.type(fl, "斗篷")  # 不在本英雄池的古董
        self.assertEqual(self.names(fl), ["item_cloak"])
        self.assertEqual(fl._grid_shown["groups"][0]["title"], "其他装备（不在本英雄池）")
        self.click(fl, "item_cloak")
        self.assertEqual(app.toggled, ["item_cloak"])
        self.assertIs(fl.search_entry, ent)
        self.assertEqual(ent.get(), "斗篷")
        t = fl._grid_tiles[0]
        self.assertTrue(t["watched"])
        self.assertEqual(fl.grid_cv.itemcget(t["border"], "outline"), floater.C["gold"])
        self.assertIn("已收藏 1", fl.txt.get("1.0", "end"))
        self.assertIn("关注", fl.txt.get("1.0", "end"))

    def test_no_match_and_clear_restores(self):
        app, fl = self.make()
        before = self.names(fl)
        self.type(fl, "zzzz")
        self.assertEqual(fl._grid_tiles, [])
        texts = [fl.grid_cv.itemcget(i, "text") for i in fl.grid_cv.find_all() if fl.grid_cv.type(i) == "text"]
        self.assertEqual(texts, ["没有找到匹配的装备"])
        fl._search_clear.event_generate("<ButtonRelease-1>")
        fl.root.update()
        self.assertEqual(fl.search_query(), "")
        self.assertEqual(self.names(fl), before)  # 清空后回到本英雄商店池分组
        self.assertTrue(fl._search_ph.winfo_ismapped())

    def test_new_hero_clears_search(self):
        app, fl = self.make()
        self.type(fl, "丁")
        app.hero = None
        fl.refresh(force=True)
        fl.root.update()
        self.assertEqual(fl.search_query(), "")

    def ex(self, fl):
        ov = floater.overlay
        return ov._user32.GetWindowLongPtrW(fl.panel_hwnd, ov.GWL_EXSTYLE)

    @unittest.skipUnless(floater.overlay.IS_WIN, "只在 Windows 上有 WS_EX_NOACTIVATE")
    def test_focus_only_while_searching(self):
        import ctypes
        from ctypes import wintypes
        ov = floater.overlay
        get = ctypes.windll.user32.GetLayeredWindowAttributes
        get.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.COLORREF), ctypes.POINTER(ctypes.c_ubyte),
                        ctypes.POINTER(wintypes.DWORD)]

        def alpha():
            k, a, f = wintypes.COLORREF(), ctypes.c_ubyte(), wintypes.DWORD()
            self.assertTrue(get(fl.panel_hwnd, ctypes.byref(k), ctypes.byref(a), ctypes.byref(f)))
            return a.value

        app, fl = self.make()
        fl.set_opacity(0.7)
        a70 = int(round(0.7 * 255))
        self.assertTrue(self.ex(fl) & ov.WS_EX_NOACTIVATE)
        # 平时点图标收藏：不获焦
        self.click(fl, "item_d")
        self.assertFalse(fl._search_active)
        self.assertTrue(self.ex(fl) & ov.WS_EX_NOACTIVATE)
        # 点搜索框：临时允许获焦，置顶和不透明度不变
        fl.search_entry.event_generate("<ButtonPress-1>", x=5, y=5)
        fl.root.update()
        self.assertTrue(fl._search_active)
        self.assertFalse(self.ex(fl) & ov.WS_EX_NOACTIVATE)
        self.assertTrue(self.ex(fl) & ov.WS_EX_TOPMOST)
        self.assertEqual(alpha(), a70)
        self.assertEqual(fl._search_bar.cget("highlightbackground"), floater.C["btn_on_line"])
        self.type(fl, "极")
        self.assertEqual(self.names(fl), ["item_apex"])
        self.click(fl, "item_apex")  # 输入状态下点过滤结果收藏：搜索词保留
        self.assertEqual(app.toggled[-1], "item_apex")
        self.assertEqual(fl.search_query(), "极")
        # Esc：清空搜索词、退出输入，恢复 WS_EX_NOACTIVATE
        self.assertTrue(fl.search_entry.bind("<Escape>"))  # 按键事件只发给有焦点的窗口，测试里直接调用处理函数
        self.assertEqual(fl._search_escape(), "break")
        fl.root.update()
        self.assertFalse(fl._search_active)
        self.assertEqual(fl.search_query(), "")
        self.assertTrue(self.ex(fl) & ov.WS_EX_NOACTIVATE)
        self.assertTrue(self.ex(fl) & ov.WS_EX_TOPMOST)
        self.assertEqual(alpha(), a70)
        self.assertEqual(fl._search_bar.cget("highlightbackground"), floater.C["line"])
        # 失焦（点回游戏）：恢复，搜索词保留
        fl._search_activate()
        self.type(fl, "丁")
        fl.panel.focus_set()
        fl._check_search_focus()
        self.assertFalse(fl._search_active)
        self.assertTrue(self.ex(fl) & ov.WS_EX_NOACTIVATE)
        self.assertEqual(fl.search_query(), "丁")
        # 收起面板：恢复
        fl._search_activate()
        self.assertFalse(self.ex(fl) & ov.WS_EX_NOACTIVATE)
        fl.toggle()
        self.assertFalse(fl._search_active)
        self.assertTrue(self.ex(fl) & ov.WS_EX_NOACTIVATE)
        # 鼠标穿透开着时不进入输入状态
        fl.toggle()
        fl.root.update()
        fl.set_click_through(True)
        fl._search_activate()
        self.assertFalse(fl._search_active)


class _RouteApp(_GridApp):
    """带高难通关路线（advisor 的 builds）和一键收藏的假 App。"""
    ROUTES = [("p1", 7, 2511, ["item_d", "item_apex", "item_c"]), ("p2", 5, 2000, ["item_vambrace", "item_cloak"])]

    def __init__(self, **kw):
        super().__init__(**kw)
        self.batches = []

    def advice(self):
        a = super().advice()
        cat = self.cat
        a["builds"] = [{"id": pid, "diff": diff, "sec": sec,
                        "items": [{"name": n, "cn": cat.cn(n), "watched": n in self.watch, "owned": n in self.items,
                                   "antique": cat.kind(n) == "antique", "known": True} for n in names]}
                       for pid, diff, sec, names in self.ROUTES]
        return a

    def apply_watch_batch(self, hero, items, replace=False):
        self.batches.append((hero, list(items), replace))
        for n in items:
            if n not in self.watch:
                self.watch.insert(0, n)
        return {"ok": True}


class RoutesPanelTest(unittest.TestCase):
    """悬浮面板里的「高难路线（难6+）」：默认收起、点开显示前 3 套、点图标单件收藏、「全收藏」一键加入、随大小和透明度热更新。"""

    def make(self, **kw):
        import tkinter as tk
        app = _RouteApp(**kw)
        try:
            fl = floater.Floater(app, open_details=lambda: None, cfg=app.cfg, use_hotkeys=False, log=lambda *a: None)
        except tk.TclError as e:
            self.skipTest(f"没有可用的 Tk 显示：{e}")
        self.addCleanup(fl.root.destroy)
        fl.refresh(force=True)
        fl.toggle()
        fl.root.update()
        return app, fl

    def hits(self, fl, kind):
        return [h for h in fl._route_hits if h["kind"] == kind]

    def click(self, fl, h):
        x0, y0, x1, y1 = h["rect"]
        fl.route_cv.event_generate("<ButtonRelease-1>", x=int((x0 + x1) / 2), y=int((y0 + y1) / 2))
        fl.root.update()

    def texts(self, cv):
        return [cv.itemcget(i, "text") for i in cv.find_all() if cv.type(i) == "text"]

    def test_pure_rows(self):
        self.assertEqual(floater.build_time(2511), "41分51秒")
        self.assertEqual(floater.build_time(None), "")
        adv = _RouteApp(watch=["item_vambrace", "item_cloak"]).advice()
        rows = floater.route_rows(adv)
        self.assertEqual([(r["diff"], r["hi"], r["time"]) for r in rows], [(7, True, "41分51秒"), (5, False, "33分20秒")])
        self.assertEqual(rows[0]["names"], ["item_d", "item_apex", "item_c"])
        self.assertTrue(rows[1]["all_watched"])
        adv["builds"] = adv["builds"] * 3
        self.assertEqual(len(floater.route_rows(adv)), floater.ROUTE_MAX)  # 最多前 3 套
        self.assertEqual(floater.route_rows(dict(adv, hero=None)), [])
        self.assertEqual(compose(dict(adv, builds=[]))["routes"], [])  # 旧数据没有 builds：不显示折叠区

    def test_folded_by_default_and_toggles(self):
        app, fl = self.make(watch=["item_d"])
        self.assertFalse(fl.routes_open())
        self.assertIsNone(fl.route_cv)
        text = fl.txt.get("1.0", "end")
        self.assertIn("▸ 高难路线（难6+）", text)
        self.assertIn("2 套", text)
        self.assertLess(text.index("商店选装"), text.index("高难路线"))  # 紧跟在商店选装后面
        h0 = fl._panel_h
        idx = fl.txt.search("高难路线", "1.0")
        x, y, w, h = fl.txt.bbox(idx)
        fl.txt.event_generate("<Motion>", x=x + 2, y=y + h // 2)
        fl.txt.event_generate("<ButtonRelease-1>", x=x + 2, y=y + h // 2)  # 点折叠头
        fl.root.update()
        self.assertTrue(fl.routes_open())
        self.assertTrue(fl.route_cv.winfo_ismapped())
        self.assertGreater(fl._panel_h, h0)
        self.assertIn("▾ 高难路线", fl.txt.get("1.0", "end"))
        self.assertEqual(len(self.hits(fl, "batch")), 2)
        self.assertEqual(len(self.hits(fl, "item")), 5)
        labels = self.texts(fl.route_cv)
        for s in ("难7", "难5", "41分51秒", "全收藏"):
            self.assertIn(s, labels)
        self.assertLessEqual(int(fl.route_cv.cget("width")), fl.txt.winfo_width())
        self.assertTrue(all(h["rect"][2] <= int(fl.route_cv.cget("width")) for h in fl._route_hits))
        fl.refresh(force=True)  # 刷新后保持展开
        self.assertTrue(fl.routes_open())
        fl.toggle_routes()
        self.assertFalse(fl.routes_open())
        self.assertIsNone(fl.route_cv)

    def test_click_icon_and_batch_watch(self):
        app, fl = self.make()
        fl.toggle_routes(True)
        fl.root.update()
        apex = next(h for h in self.hits(fl, "item") if h["name"] == "item_apex")
        self.click(fl, apex)  # 单击图标：单件收藏
        self.assertEqual(app.toggled, ["item_apex"])
        apex = next(h for h in self.hits(fl, "item") if h["name"] == "item_apex")
        self.assertEqual(fl.route_cv.itemcget(apex["border"], "outline"), floater.C["gold"])
        self.click(fl, self.hits(fl, "batch")[0])  # 「全收藏」
        self.assertEqual(app.batches, [(None, ["item_d", "item_apex", "item_c"], False)])
        self.assertTrue(fl.routes_open())
        first = [h for h in self.hits(fl, "item") if h["row"] == 0]
        self.assertTrue(all(h["watched"] for h in first))
        self.assertTrue(all(fl.route_cv.itemcget(h["border"], "outline") == floater.C["gold"] for h in first))
        self.assertTrue(self.hits(fl, "batch")[0]["done"])
        self.assertIn("已收藏", self.texts(fl.route_cv))
        self.assertIn("关注", fl.txt.get("1.0", "end"))  # 关注区立刻出现
        self.click(fl, self.hits(fl, "batch")[0])  # 已全收藏：再点不重复调用
        self.assertEqual(len(app.batches), 1)

    def test_hover_tip(self):
        app, fl = self.make()
        fl.toggle_routes(True)
        fl.root.update()
        h = self.hits(fl, "item")[0]
        x0, y0, x1, y1 = h["rect"]
        cv = fl.route_cv
        cv.event_generate("<Motion>", x=int((x0 + x1) / 2), y=int((y0 + y1) / 2), rootx=cv.winfo_rootx() + int(x0) + 3,
                          rooty=cv.winfo_rooty() + int(y0) + 3)
        fl.root.update()
        self.assertEqual(fl._tip_item, h["name"])
        self.assertNotEqual(cv.itemcget(h["border"], "outline"), h["color"])
        cv.event_generate("<Leave>")
        self.assertEqual(cv.itemcget(h["border"], "outline"), h["color"])
        if fl._tip_hide_job:
            fl.root.after_cancel(fl._tip_hide_job)
        fl._hide_tip()

    def test_scale_and_opacity_hot_update(self):
        app, fl = self.make()
        fl.toggle_routes(True)
        fl.root.update()
        for s in (1.5, 0.8, 1.0):
            fl.set_scale(s)
            fl.root.update()
            self.assertTrue(fl.routes_open())
            h = self.hits(fl, "item")[0]
            x0, y0, x1, y1 = h["rect"]
            self.assertEqual((round(x1 - x0), round(y1 - y0)), (fl.px(floater.ROUTE_W), fl.px(floater.ROUTE_H)), s)
            self.assertIn(fl.px(floater.ROUTE_H), app.icons.heights)
            self.assertLessEqual(int(fl.route_cv.cget("width")), fl.txt.winfo_width())
            self.assertTrue(all(hh["rect"][2] <= int(fl.route_cv.cget("width")) for hh in fl._route_hits))
        self.assertTrue(fl.set_opacity(0.6))
        fl.root.update()
        self.assertEqual(fl.opacity, 0.6)
        self.assertTrue(fl.route_cv.winfo_ismapped())


if __name__ == "__main__":
    unittest.main()
