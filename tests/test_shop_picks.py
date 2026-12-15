"""买装备时在游戏商店里显示通关局选取率角标：没关注装备也工作、和关注金框 / 配件青框共存不重叠、开关立刻生效、
★ 规则（主商品和限时特惠分组，最高且 >= 10%）、没有选取率记录的基础散件不贴、1080p / 4K / 窗口化偏移对齐。
用合成的商店画面，不截真实屏幕。"""
import unittest
from types import SimpleNamespace
from unittest import mock

from midway import advisor, shopscan
from midway.metastats import MetaStats
from midway.shopwatch import HOLD, ShopWatcher
from tests.test_shopscan import H, W, FakeIcons, gamedata, near, shop_canvas
from tests.test_windowed import windowed_shop

HERO = "npc_dota_hero_t"


def pick_meta(items=None, regulars=None, n=500):
    """该英雄 n 人次的全服样本；items：{物品: [通关局 %, 全对局 %, 人次]}；regulars：全英雄回退数据。"""
    items = {"item_fa": [41.0, 30.0, 200], "item_fc": [0.0, 0.0, 0], "item_lim": [25.0, 20.0, 90]} \
        if items is None else items
    regulars = {"item_fb": [18.0, 12.0, 300, 5000, "all"]} if regulars is None else regulars
    return MetaStats({"schema": 1, "heroes": {HERO: {"n": n, "n5": 0, "items": items, "souvenirs": {},
                                                     "augments": {}}},
                      "global": {"regulars": regulars}})


def offer(name, x, y=100.0, w=36.0, h=26.0, kind="offer", lum=1.0):
    return shopscan.Offer(name, 0.95, (x, y, w, h), kind=kind, lum=lum)


def picks_of(table):
    return lambda n: table.get(n)


class PlanShopHintsTest(unittest.TestCase):
    def test_star_on_highest_main_offer_limited_grouped_separately(self):
        offers = [offer("a", 100), offer("b", 251), offer("c", 402), offer("lim", 560, 160, 31, 23, "limited")]
        table = {"a": {"win_pct": 41.2, "scope": "hero"}, "b": {"win_pct": 23.0, "scope": "hero"},
                 "c": {"win_pct": 0.0, "scope": "hero"}, "lim": {"win_pct": 60.0, "scope": "hero"}}
        hs = shopscan.plan_shop_hints(offers, picks_of(table), {"a": "甲", "b": "乙", "c": "丙", "lim": "特"}.get)
        self.assertEqual([shopscan.hint_text(h) for h in hs], ["★ 通关 41%", "通关 23%", "通关 0%", "★ 通关 60%"])
        self.assertEqual([shopscan.hint_style(h) for h in hs], ["top", "normal", "zero", "top"])
        self.assertEqual([h.where for h in hs], ["offer", "offer", "offer", "limited"])  # 限时特惠不压掉主商品的 ★
        self.assertTrue(all(h.basis == "win" for h in hs))

    def test_star_needs_ten_percent_and_ties_all_marked(self):
        offers = [offer("a", 100), offer("b", 251), offer("c", 402)]
        low = {"a": {"win_pct": 9.9}, "b": {"win_pct": 4.0}, "c": {"win_pct": 0.0}}
        self.assertFalse(any(h.top for h in shopscan.plan_shop_hints(offers, picks_of(low))))
        tie = {"a": {"win_pct": 33.0}, "b": {"win_pct": 33.0}, "c": {"win_pct": 10.0}}
        self.assertEqual([h.top for h in shopscan.plan_shop_hints(offers, picks_of(tie))], [True, True, False])
        ten = {"a": {"win_pct": 10.0}, "b": {"win_pct": 2.0}}
        self.assertEqual([h.top for h in shopscan.plan_shop_hints(offers, picks_of(ten))], [True, False])

    def test_approx_marks_for_global_and_low_sample(self):
        offers = [offer("a", 100), offer("b", 251), offer("c", 402)]
        table = {"a": {"win_pct": 18.0, "scope": "global"}, "b": {"win_pct": 12.0, "scope": "hero", "low_sample": True},
                 "c": {"win_pct": 0.4, "scope": "hero"}}
        hs = shopscan.plan_shop_hints(offers, picks_of(table))
        self.assertEqual([shopscan.hint_text(h) for h in hs], ["★ 通关 ~18%", "通关 ~12%", "通关 <1%"])
        self.assertEqual([shopscan.hint_style(h) for h in hs], ["top", "zero", "zero"])  # 回退 / 低选用暗灰铭牌

    def test_no_record_basic_items_souvenirs_bought_limited_and_rows_skipped(self):
        a = offer("a", 100)
        a.rows = [shopscan.Hit("part", 0.95, (60, 150, 31, 23))]
        offers = [a, offer("basic", 251), offer("c", 402),
                  offer("sv", 560, 160, 31, 23, "limited"), offer("bought", 560, 210, 31, 23, "limited", lum=0.3)]
        table = {"a": {"win_pct": 30.0}, "c": {"win_pct": 12.0}, "sv": {"win_pct": 50.0},
                 "bought": {"win_pct": 70.0}, "part": {"win_pct": 90.0}}
        skipped = []
        hs = shopscan.plan_shop_hints(offers, picks_of(table), kind_of=lambda n: "souvenir" if n == "sv" else "item",
                                      skipped=skipped)
        self.assertEqual([h.name for h in hs], ["a", "c"])  # 配件行不贴
        self.assertEqual(skipped, ["basic", "sv", "bought"])

    def test_frame_attached_only_to_marked_offer_in_screen_coords(self):
        offers = [offer("a", 100), offer("b", 251)]
        ox, oy = -1600, 120
        marks = [shopscan.Mark((251 + ox, 100 + oy, 36.0, 26.0), "part", "b", "乙", ["目标"])]
        hs = shopscan.plan_shop_hints(offers, picks_of({"a": {"win_pct": 5.0}, "b": {"win_pct": 6.0}}),
                                      offset=(ox, oy), marks=marks)
        self.assertEqual(hs[0].rect, (100 + ox, 100 + oy, 36.0, 26.0))
        self.assertIsNone(hs[0].frame)
        self.assertEqual(hs[1].frame, shopscan.frame_geometry(marks[0].rect, "part")[:4])
        self.assertIn(hs[1].frame, hs[0].avoid)  # 别的商品的框也不能压
        self.assertNotIn(hs[1].frame, hs[1].avoid)


class GeometryTest(unittest.TestCase):
    """角标和框共存：摆在框外上方，留缝，不压框线、不挡图标；上方放不下或会压到别的商品时放下方。"""

    @staticmethod
    def overlap(a, b):
        return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]

    def test_above_frame_with_gap_at_1080p_4k_and_720p(self):
        for s, clip in ((1.0, (0, 0, 1920, 1080)), (2.0, (0, 0, 3840, 2160)), (720 / 1080, (-1600, 120, 1280, 720))):
            for kind in ("watch", "part"):
                with self.subTest(scale=s, kind=kind):
                    fh = shopscan.FINAL_H * s
                    icon = (clip[0] + 504 * s, clip[1] + shopscan.FINAL_Y * s, fh * 88 / 64, fh)
                    frame = shopscan.frame_geometry(icon, kind)[:4]
                    px = shopscan.hint_font_px(fh)
                    bw, bh = round(px * 6), round(px * 1.6)
                    X, Y, above = shopscan.hint_geometry(icon, bw, bh, clip, frame)
                    self.assertTrue(above)
                    self.assertLessEqual(Y + bh, frame[1] - 3)  # 框外，至少留 3 像素
                    self.assertFalse(self.overlap((X, Y, bw, bh), frame))
                    self.assertFalse(self.overlap((X, Y, bw, bh), icon))
                    self.assertAlmostEqual(X + bw / 2, icon[0] + icon[2] / 2, delta=1)
                    self.assertGreaterEqual(Y, clip[1])

    def test_falls_below_frame_at_top_edge(self):
        icon = (300, 12, 71, 52)
        frame = shopscan.frame_geometry(icon, "watch")[:4]
        X, Y, above = shopscan.hint_geometry(icon, 70, 18, (0, 0, 1920, 1080), frame)
        self.assertFalse(above)
        self.assertGreaterEqual(Y, frame[1] + frame[3] + 3)

    def test_moves_below_when_above_would_cover_another_offer(self):
        upper = (1500, 300, 62, 45)  # 上一条限时特惠的图标
        icon = (1500, 360, 62, 45)
        X, Y, above = shopscan.hint_geometry(icon, 60, 18, (0, 0, 1920, 1080), None, (upper,))
        self.assertFalse(above)
        self.assertFalse(self.overlap((X, Y, 60, 18), upper))
        self.assertFalse(self.overlap((X, Y, 60, 18), icon))


class WatcherShopPickTest(unittest.TestCase):
    def setUp(self):
        self.cat = advisor.Catalog(gamedata(), None, pick_meta())
        self.canvas, self.where = shop_canvas()
        self.img = self.canvas.image()
        self.rect = [(100, 50, W, H)]
        self.now = [10.0]
        self.logs = []
        self.grabs = []

        def grab_window(r):
            def grab(x, y, ww, hh):
                self.grabs.append((x, y, ww, hh))
                return self.img.crop(x, y, ww, hh)
            return grab

        self.w = ShopWatcher(self.cat, FakeIcons(), log=self.logs.append, foreground=lambda: self.rect[0],
                             grab_window=grab_window, clock=lambda: self.now[0])
        self.st = {"hero_name": HERO, "gold": 0, "abilities": [], "items": []}

    def picks(self):
        return [h for h in self.w.hint_snapshot()[1] if h.basis == "win"]

    def test_works_without_watch_list(self):
        adv = advisor.analyze(self.cat, self.st, [])
        self.assertFalse(adv["watch"])
        self.w.update(adv)
        self.assertEqual(self.w.step(), 0.5)
        hs = self.picks()
        self.assertEqual([(h.name, shopscan.hint_text(h)) for h in hs],
                         [("item_fa", "★ 通关 41%"), ("item_fb", "通关 ~18%"), ("item_fc", "通关 0%"),
                          ("item_lim", "★ 通关 25%")])
        self.assertEqual(self.w.snapshot()[1], [])  # 没关注：不画框
        x, y, ww, hh = self.where["item_fa"]
        self.assertTrue(near(hs[0].rect, (x + 100, y + 50, ww, hh)))  # 屏幕坐标
        self.assertTrue(all(h.frame is None for h in hs))
        line = next(x for x in self.logs if x.startswith("商店选取率："))
        self.assertEqual(line, "商店选取率：成品甲 ★ 通关 41%、成品乙 通关 ~18%、成品丙 通关 0%；限时特惠 特惠 ★ 通关 25%")
        n = len(self.logs)
        self.w.step()
        self.assertEqual(len(self.logs), n)  # 没变化不刷屏

    def test_shares_one_capture_with_shop_marks(self):
        self.w.update(advisor.analyze(self.cat, self.st, []))
        self.w.step()
        only_picks = list(self.grabs)
        self.grabs.clear()
        w2 = ShopWatcher(self.cat, FakeIcons(), log=lambda *a: None, foreground=lambda: self.rect[0],
                         grab_window=lambda r: (lambda *a: self.grabs.append(a) or self.img.crop(*a)),
                         clock=lambda: self.now[0])
        w2.pick_enabled = False
        w2.update(advisor.analyze(self.cat, self.st, ["item_fb"]))
        w2.step()
        self.assertEqual(len(only_picks), len(self.grabs))  # 加了选取率角标，截屏次数和只画框时一样

    def test_coexists_with_watch_frame(self):
        self.w.update(advisor.analyze(self.cat, self.st, ["item_fb"]))
        self.w.step()
        marks = self.w.snapshot()[1]
        self.assertEqual([(m.kind, m.name) for m in marks], [("watch", "item_fb")])
        fb = next(h for h in self.picks() if h.name == "item_fb")
        frame = shopscan.frame_geometry(marks[0].rect, "watch")[:4]
        self.assertEqual(fb.frame, frame)
        bw, bh = 60, 16
        X, Y, above = shopscan.hint_geometry(fb.rect, bw, bh, self.w.rect, fb.frame, fb.avoid)
        self.assertTrue(above)
        self.assertLessEqual(Y + bh, frame[1] - 3)  # 在金框上面的外侧，不压框线
        self.assertTrue(any("成品乙 通关 ~18%（框外）" in x for x in self.logs), self.logs)
        self.assertIn("  画框 1 个：金 成品乙", self.logs)  # 原来的商店日志照旧

    def test_switch_off_clears_and_no_hero_no_scan(self):
        self.w.update(advisor.analyze(self.cat, self.st, []))
        self.w.step()
        self.assertEqual(len(self.picks()), 4)
        self.w.pick_enabled = False
        self.assertEqual(self.w.step(), 1.0)  # 没有别的功能要读屏：不截屏
        self.assertEqual(self.w.hint_snapshot()[1], [])
        self.assertIn("商店选取率：商店关了，角标撤下", self.logs)
        self.w.pick_enabled = True
        self.w.step()
        self.assertEqual(len(self.picks()), 4)
        w2 = ShopWatcher(self.cat, FakeIcons(), log=lambda *a: None, foreground=lambda: self.rect[0],
                         grab_window=lambda r: (lambda *a: self.img.crop(*a)), clock=lambda: 10.0)
        w2.update(advisor.analyze(self.cat, {"items": [], "abilities": []}, []))  # 还不知道英雄
        self.assertEqual(w2.step(), 1.0)
        self.assertEqual(w2.hint_snapshot()[1], [])

    def test_hold_then_clear_after_shop_closes(self):
        self.w.update(advisor.analyze(self.cat, self.st, []))
        self.w.step()
        from tests.test_shopscan import Canvas
        self.img = Canvas().image()  # 商店关了
        self.now[0] += 0.5
        self.w.step()
        self.assertEqual(len(self.picks()), 4)  # 短暂认不出：先留着
        self.now[0] += HOLD + 0.1
        self.w.step()
        self.assertEqual(self.picks(), [])
        self.assertIn("商店选取率：商店关了，角标撤下", self.logs)

    def test_basic_items_without_record_not_labelled(self):
        cat = advisor.Catalog(gamedata(), None, pick_meta(items={"item_fa": [41.0, 30.0, 200]}, regulars={}))
        w = ShopWatcher(cat, FakeIcons(), log=self.logs.append, foreground=lambda: self.rect[0],
                        grab_window=lambda r: (lambda *a: self.img.crop(*a)), clock=lambda: 10.0)
        w.update(advisor.analyze(cat, self.st, []))
        w.step()
        self.assertEqual([h.name for h in w.hint_snapshot()[1]], ["item_fa"])
        line = next(x for x in self.logs if x.startswith("商店选取率："))
        self.assertIn("没有选取率记录、不贴：成品乙、成品丙、特惠", line)

    def test_no_meta_no_hints(self):
        cat = advisor.Catalog(gamedata(), None)  # 没有选取率数据文件
        w = ShopWatcher(cat, FakeIcons(), log=lambda *a: None, foreground=lambda: self.rect[0],
                        grab_window=lambda r: (lambda *a: self.img.crop(*a)), clock=lambda: 10.0)
        w.update(advisor.analyze(cat, self.st, []))
        w.step()
        self.assertEqual(w.hint_snapshot()[1], [])


class WindowedAlignmentTest(unittest.TestCase):
    """1080p、4K 无边框、副屏窗口化：角标对准的是屏幕坐标里的商品图标，摆在图标上方。"""

    def test_alignment(self):
        cat = advisor.Catalog(gamedata(), None, pick_meta())
        st = {"hero_name": HERO, "gold": 0, "abilities": [], "items": []}
        for W_, H_, ox, oy in ((1920, 1080, 0, 0), (3840, 2160, 0, 0), (1280, 720, -1600, 120)):
            with self.subTest(size=(W_, H_)):
                canvas, where = windowed_shop(W_, H_)
                img = canvas.image()
                w = ShopWatcher(cat, FakeIcons(), log=lambda *a: None, foreground=lambda: (ox, oy, W_, H_),
                                grab_window=lambda r: (lambda *a: img.crop(*a)), clock=lambda: 10.0)
                w.update(advisor.analyze(cat, st, ["item_fc"]))
                w.step()
                hs = {h.name: h for h in w.hint_snapshot()[1]}
                self.assertEqual(set(hs), {"item_fa", "item_fb", "item_fc"})
                tol = 3 * H_ / 1080 + 1.5
                for n, h in hs.items():
                    x, y, ww, hh = where[n]
                    self.assertTrue(near(h.rect, (x + ox, y + oy, ww, hh), tol=tol), (n, h.rect))
                    px = shopscan.hint_font_px(h.rect[3])
                    bw, bh = px * 6, round(px * 1.6)
                    X, Y, above = shopscan.hint_geometry(h.rect, bw, bh, w.rect, h.frame, h.avoid)
                    box = h.frame or h.rect
                    self.assertTrue(above)
                    self.assertLessEqual(Y + bh, box[1] - 3)
                    self.assertGreaterEqual(X, ox)
                self.assertIsNotNone(hs["item_fc"].frame)  # 关注的那件同时有金框


class FloaterSwitchTest(unittest.TestCase):
    """悬浮窗按开关过滤角标：关掉「买装备时在商店里显示选取率」立刻撤下商店角标，纪念品角标不受影响；反之亦然。"""

    def test_independent_switches(self):
        from midway.floater import Floater
        shop_hint = shopscan.Hint((100, 200, 71, 52), "item_fa", "甲", 41.0, True, where="offer", basis="win")
        sv_hint = shopscan.Hint((800, 300, 80, 80), "s0", "纪念品0", 64.0, True)
        shop = SimpleNamespace(enabled=True, souvenir_enabled=True, pick_enabled=True, rect=(0, 0, 1920, 1080),
                               snapshot=lambda: (1, []), hint_snapshot=lambda: (1, [shop_hint, sv_hint]),
                               stale=lambda r: False)
        shown = {}

        def fake(key):
            return SimpleNamespace(show=lambda xs, *a: shown.__setitem__(key, list(xs)), shown=lambda: 0,
                                   keep_on_top=lambda: None)

        fl = SimpleNamespace(shop=shop, marks=fake("marks"), badges=fake("badges"), _hidden_user=False,
                             _marks_state=None, _marks_raised=0.0, refresh=lambda: None,
                             root=SimpleNamespace(after=lambda *a: None))
        with mock.patch("midway.overlay.foreground_dota", return_value=1), \
                mock.patch("midway.screencap.client_rect", return_value=(0, 0, 1920, 1080)):
            Floater._sync_marks(fl, {}, 1.0)  # 默认都开
            self.assertEqual(shown["badges"], [shop_hint, sv_hint])
            self.assertTrue(shop.pick_enabled)
            Floater._sync_marks(fl, {"shop_pick_hints": False}, 2.0)
            self.assertEqual(shown["badges"], [sv_hint])
            self.assertFalse(shop.pick_enabled)  # 读屏线程也不再贴商店角标
            self.assertTrue(shop.souvenir_enabled)
            Floater._sync_marks(fl, {"souvenir_hints": False}, 3.0)
            self.assertEqual(shown["badges"], [shop_hint])
            Floater._sync_marks(fl, {"shop_marks": False}, 4.0)
            self.assertEqual(shown["badges"], [shop_hint, sv_hint])  # 关画框不影响角标
            self.assertFalse(shop.enabled)


class BadgePoolTest(unittest.TestCase):
    """角标窗口池够主商店 + 限时特惠一起用，摆出来的角标不压框、不挡图标（需要 Tk）。"""

    def setUp(self):
        import tkinter as tk
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"没有图形界面：{e}")
        self.root.withdraw()

    def tearDown(self):
        self.root.destroy()

    def test_pool_covers_shop_and_badges_clear_of_frames(self):
        from midway.floater import HINT_POOL, SouvenirBadges
        self.assertGreaterEqual(HINT_POOL, 8)
        b = SouvenirBadges(self.root, "TkDefaultFont")
        hs = []
        for i in range(4):  # 主商店 4 件，第二件画了金框
            icon = (504 + i * shopscan.COL_PITCH, shopscan.FINAL_Y, 71.5, 52.0)
            frame = shopscan.frame_geometry(icon, "watch")[:4] if i == 1 else None
            hs.append(shopscan.Hint(icon, f"item_{i}", f"商品{i}", 40.0 - i * 10, i == 0, where="offer", basis="win",
                                    frame=frame))
        for k in range(3):  # 限时特惠 3 件
            hs.append(shopscan.Hint((1640, 330 + k * 80, 47.0, 36.0), f"lim_{k}", f"特惠{k}", 20.0, False,
                                    where="limited", basis="win"))
        b.show(hs, (0, 0, 1920, 1080))
        self.assertEqual(len(b.wins), HINT_POOL)  # 不临时建窗
        self.assertEqual(b.shown(), 7)
        for (X, Y, bw, bh, style), h in zip(b.placed, hs):
            box = h.frame or h.rect
            self.assertLessEqual(Y + bh, box[1] - 3, (X, Y, bw, bh, box))
            self.assertFalse(GeometryTest.overlap((X, Y, bw, bh), h.rect))
        self.assertEqual(b.placed[0][4], "top")
        b.clear()
        self.assertEqual(b.shown(), 0)


if __name__ == "__main__":
    unittest.main()
