"""Dota 2 窗口化适配：显示模式判定、客户区坐标、截图范围裁剪、多屏负坐标、窗口移动 / 改大小、非 16:9、悬浮圆标位置。"""
import unittest
from unittest import mock

from midway import advisor, overlay, screencap, shopscan
from midway.floater import initial_position, pick_text
from midway.shopwatch import ShopWatcher
from tests.test_shopscan import Canvas, FakeIcons, gamedata, near, templates

COLS = [("item_fa", ["item_x", "item_y"]), ("item_fb", ["item_z", "item_w"]), ("item_fc", ["item_x", "item_v"])]


def windowed_shop(W: int, H: int, s: float | None = None):
    """W×H 的游戏画面（客户区）里按缩放 s（默认 H/1080）摆一个三栏商店。返回 (画布, {物品: 位置})。"""
    s = s or H / 1080
    c, where = Canvas(W, H), {}
    for i, (final, parts) in enumerate(COLS):
        cx = 504 * s + i * shopscan.COL_PITCH * s
        fh = shopscan.FINAL_H * s
        where[final] = c.paste(final, cx - fh * 88 / 64 / 2, shopscan.FINAL_Y * s, fh)
        rh = shopscan.ROW_H * s
        for k, p in enumerate(parts):
            y = shopscan.ROW_TOP * s + k * 72.5 * s
            where[(final, p)] = c.paste(p, cx + shopscan.ROW_DX * s - rh * 88 / 64 / 2, y, rh)
    return c, where


def scan(scanner, img, W, H, now=0.0, names=("item_fa", "item_fb", "item_fc"), cat=None):
    cat = cat or advisor.Catalog(gamedata(), None)
    return scanner.scan(lambda x, y, w, h: img.crop(x, y, w, h), W, H, list(names), shopscan.parts_lookup(cat), now)


class DisplayModeTest(unittest.TestCase):
    def test_video_txt_three_modes(self):
        self.assertEqual(overlay.parse_video({"setting.fullscreen": "1", "setting.nowindowborder": "0"}), "fullscreen")
        self.assertEqual(overlay.parse_video({"setting.fullscreen": "0", "setting.nowindowborder": "1"}), "borderless")
        self.assertEqual(overlay.parse_video({"setting.fullscreen": "0", "setting.nowindowborder": "0"}), "windowed")
        self.assertEqual(overlay.parse_video({}), "windowed")

    def test_live_window_style(self):
        WS_POPUP, WS_SYSMENU, WS_THICKFRAME = 0x80000000, 0x00080000, 0x00040000
        windowed = overlay.WS_CAPTION | WS_SYSMENU | WS_THICKFRAME  # 普通窗口：标题栏 + 可拖边框
        self.assertEqual(overlay.classify_window(windowed, False), "windowed")
        self.assertEqual(overlay.classify_window(WS_POPUP, False), "borderless")
        self.assertEqual(overlay.classify_window(WS_POPUP | WS_THICKFRAME, False), "borderless")
        self.assertEqual(overlay.classify_window(WS_POPUP, True), "fullscreen")

    def test_only_exclusive_fullscreen_warns(self):
        for mode in ("windowed", "borderless", None):
            self.assertIsNone(overlay.display_note(mode))
        note = overlay.display_note("fullscreen")
        self.assertIn("无边框窗口", note)
        self.assertIn("窗口化", note)
        self.assertEqual(set(overlay.DISPLAY_NAMES), {"borderless", "windowed", "fullscreen"})

    def test_display_mode_prefers_live_window(self):
        with mock.patch.object(overlay, "live_display_mode", return_value="windowed"), \
                mock.patch.object(overlay, "dota_display_mode", return_value="borderless"):
            self.assertEqual(overlay.display_mode(), "windowed")
        with mock.patch.object(overlay, "live_display_mode", return_value=None), \
                mock.patch.object(overlay, "dota_display_mode", return_value="borderless"):
            self.assertEqual(overlay.display_mode(), "borderless")


class ClipTest(unittest.TestCase):
    def test_inside_window_and_screen(self):
        rect = (300, 200, 1280, 720)  # 窗口化：客户区左上角不在 (0, 0)
        self.assertEqual(screencap.clip_region(10, 20, 100, 50, rect, (0, 0, 1920, 1080)),
                         (310, 220, 100, 50, 10, 20))
        # 超出客户区的部分裁掉（不会截到标题栏、边框或旁边的窗口）
        self.assertEqual(screencap.clip_region(-5, 700, 100, 50, rect, (0, 0, 1920, 1080)),
                         (300, 900, 95, 20, 0, 700))
        self.assertIsNone(screencap.clip_region(1300, 0, 50, 50, rect, None))

    def test_left_monitor_negative_coords(self):
        rect = (-1600, 120, 1600, 900)  # 副屏在主屏左边
        screen = (-1920, 0, 3840, 1080)
        self.assertEqual(screencap.clip_region(0, 0, 1600, 80, rect, screen), (-1600, 120, 1600, 80, 0, 0))

    def test_window_dragged_partly_off_screen(self):
        rect = (-200, -50, 1280, 720)  # 左上角拖出了屏幕
        sx, sy, w, h, ox, oy = screencap.clip_region(0, 0, 400, 100, rect, (0, 0, 1920, 1080))
        self.assertEqual((sx, sy), (0, 0))  # 只截还在屏幕上的部分
        self.assertEqual((ox, oy), (200, 50))  # 截到的图在窗口坐标里从 (200, 50) 开始，框不会画歪
        self.assertEqual((w, h), (200, 50))
        self.assertIsNone(screencap.clip_region(0, 0, 150, 40, rect, (0, 0, 1920, 1080)))

    def test_grabber_keeps_window_coords(self):
        calls = []

        def fake_grab(x, y, w, h, ox=None, oy=None):
            calls.append((x, y, w, h, ox, oy))
            return shopscan.Image(w, h, bytes(w * h * 4), "bgra", ox, oy)

        g = screencap.window_grabber((-200, -50, 1280, 720), (0, 0, 1920, 1080), grab_fn=fake_grab)
        img = g(100, 0, 300, 100)
        self.assertEqual(calls, [(0, 0, 200, 50, 200, 50)])
        self.assertEqual((img.ox, img.oy), (200, 50))
        self.assertIsNone(img.pixel(150, 10))  # 屏幕外那块没有截
        self.assertIsNotNone(img.pixel(250, 60))

    def test_usable_size(self):
        self.assertTrue(screencap.usable((0, 0, 1280, 720)))
        self.assertTrue(screencap.usable((-1600, 0, 640, 360)))
        self.assertFalse(screencap.usable((0, 0, 639, 480)))
        self.assertFalse(screencap.usable((0, 0, 800, 300)))
        self.assertFalse(screencap.usable(None))


@unittest.skipUnless(screencap.IS_WIN, "只在 Windows 上有窗口相关的系统调用")
class ClientRectTest(unittest.TestCase):
    def test_client_area_excludes_title_bar(self):
        u = screencap._user32

        def get_client(hwnd, ref):
            r = ref._obj
            r.left, r.top, r.right, r.bottom = 0, 0, 1600, 900
            return True

        def to_screen(hwnd, ref):
            p = ref._obj
            p.x, p.y = p.x - 1608, p.y + 31  # 副屏上的窗口：客户区在标题栏（31 像素）下面
            return True

        with mock.patch.object(u, "IsIconic", return_value=False), \
                mock.patch.object(u, "GetClientRect", side_effect=get_client), \
                mock.patch.object(u, "ClientToScreen", side_effect=to_screen):
            self.assertEqual(screencap.client_rect(123), (-1608, 31, 1600, 900))
        with mock.patch.object(u, "IsIconic", return_value=True):
            self.assertIsNone(screencap.client_rect(123))  # 最小化
        self.assertIsNone(screencap.client_rect(None))

    def test_virtual_screen_contains_primary(self):
        vs = screencap.virtual_screen()
        if vs is None:
            self.skipTest("没有显示器")
        x, y, w, h = vs
        self.assertTrue(x <= 0 and y <= 0 and w > 0 and h > 0)

    def test_dota_state_keeps_floater_for_own_details_window(self):
        with mock.patch.object(overlay._user32, "GetForegroundWindow", return_value=111), \
                mock.patch.object(overlay, "window_process", return_value="msedge.exe"), \
                mock.patch.object(overlay, "find_dota_window", return_value=222), \
                mock.patch.object(overlay, "window_title", return_value="迷乱奇境助手"):
            self.assertEqual(overlay.dota_state(), (True, True))
        with mock.patch.object(overlay._user32, "GetForegroundWindow", return_value=111), \
                mock.patch.object(overlay, "window_process", return_value="explorer.exe"), \
                mock.patch.object(overlay, "find_dota_window", return_value=222), \
                mock.patch.object(overlay, "window_title", return_value="文件资源管理器"):
            self.assertEqual(overlay.dota_state(), (True, False))

    def test_live_mode_minimized_is_unknown(self):
        with mock.patch.object(overlay._user32, "IsIconic", return_value=True):
            self.assertIsNone(overlay.live_display_mode(123))
        with mock.patch.object(overlay._user32, "IsIconic", return_value=False), \
                mock.patch.object(overlay._user32, "GetWindowLongPtrW", return_value=overlay.WS_CAPTION), \
                mock.patch.object(overlay._user32, "GetForegroundWindow", return_value=999):
            self.assertEqual(overlay.live_display_mode(123), "windowed")


class ResolutionTest(unittest.TestCase):
    """常见窗口化分辨率下都能认出商店，框线粗细跟着图标大小走。"""

    def test_common_window_sizes(self):
        for W, H in ((1280, 720), (1600, 900), (2560, 1440), (1280, 1024), (2560, 1080)):
            with self.subTest(size=(W, H)):
                canvas, where = windowed_shop(W, H)
                sc = shopscan.Scanner(templates())
                offers = scan(sc, canvas.image(), W, H)
                self.assertEqual([o.name for o in offers], ["item_fa", "item_fb", "item_fc"])
                self.assertTrue(near(offers[1].rect, where["item_fb"], tol=3 * H / 1080 + 1.5))
                self.assertEqual([r.name for r in offers[0].rows], ["item_x", "item_y"])

    def test_narrow_window_falls_back_to_width_scale(self):
        W, H = 1000, 1000  # 拉成正方形的窗口：假设界面按宽度缩放
        canvas, where = windowed_shop(W, H, s=W / 1920)
        self.assertEqual(shopscan.ui_scales(W, H), [H / 1080, W / 1920])
        self.assertEqual(shopscan.ui_scales(1920, 1080), [1.0])
        sc = shopscan.Scanner(templates())
        offers = scan(sc, canvas.image(), W, H)
        self.assertEqual([o.name for o in offers], ["item_fa", "item_fb", "item_fc"])
        self.assertAlmostEqual(sc.scale, W / 1920)
        self.assertTrue(near(offers[0].rect, where["item_fa"], tol=3))
        self.assertEqual(len(scan(sc, canvas.image(), W, H, now=0.1)), 3)  # 之后按记住的比例核对

    def test_resize_invalidates_cache_immediately(self):
        canvas, _ = windowed_shop(1600, 900)
        sc = shopscan.Scanner(templates())
        self.assertEqual(len(scan(sc, canvas.image(), 1600, 900, now=5.0)), 3)
        big, where = windowed_shop(1920, 1080)
        offers = scan(sc, big.image(), 1920, 1080, now=5.1)  # 不用等 FULL_EVERY，马上按新大小重新找
        self.assertEqual(len(offers), 3)
        self.assertTrue(near(offers[2].rect, where["item_fc"], tol=4))

    def test_frame_lines_scale_with_icons(self):
        for H, t_max in ((720, 3), (900, 3), (1080, 3), (1440, 4)):
            h = shopscan.FINAL_H * H / 1080
            X, Y, Wd, Hd, t, o = shopscan.frame_geometry((500, 300, h * 88 / 64, h), "watch")
            pad = 500 - X
            self.assertLessEqual(t, t_max, H)  # 紧凑线宽，不会太粗
            self.assertGreaterEqual(pad - t - 2 * o, 1, H)  # 框在图标外面留缝，不挡图标
            self.assertLess(pad, 10.0 * H / 1080, H)  # 外扩不越过上方锁定按钮空隙
        h = shopscan.FINAL_H * 2160 / 1080
        self.assertGreaterEqual(shopscan.frame_geometry((0, 0, h * 88 / 64, h), "part")[4], 4)  # 4K 依然清楚

    def test_frame_probe_uses_screen_coords_of_offset_window(self):
        rect = (-1500 + 400.0, 200 + 300.0, 60.0, 44.0)  # 已经加上窗口位置的屏幕坐标
        X, Y, Wd, Hd, t, o = shopscan.frame_geometry(rect, "part")
        px, py = shopscan.frame_probe(rect, "part")
        self.assertTrue(X < px < X + Wd and Y + o <= py < Y + o + t)
        self.assertLess(px, 0)


class WatcherWindowTest(unittest.TestCase):
    def setUp(self):
        self.cat = advisor.Catalog(gamedata(), None)
        self.canvas, self.where = windowed_shop(1600, 900)
        self.img = self.canvas.image()
        self.rect = [(-1600, 120, 1600, 900)]  # 副屏上的窗口化游戏
        self.w = ShopWatcher(self.cat, FakeIcons(), log=lambda *a: None, foreground=lambda: self.rect[0],
                             grab_window=lambda r: (lambda x, y, ww, hh: self.img.crop(x, y, ww, hh)),
                             clock=lambda: 10.0)
        st = {"hero_name": "npc_dota_hero_t", "gold": 0, "abilities": [], "items": []}
        self.w.update(advisor.analyze(self.cat, st, ["item_fb"]))

    def test_marks_follow_window_moves(self):
        self.w.step()
        marks = self.w.snapshot()[1]
        x, y, ww, hh = self.where["item_fb"]
        self.assertTrue(near(marks[0].rect, (x - 1600, y + 120, ww, hh), tol=4), marks[0].rect)
        self.assertFalse(self.w.stale(self.rect[0]))
        self.rect[0] = (-1300, 300, 1600, 900)  # 拖动了游戏窗口
        self.assertTrue(self.w.stale(self.rect[0]))  # 悬浮窗据此马上撤框
        self.w.step()
        marks = self.w.snapshot()[1]
        self.assertTrue(near(marks[0].rect, (x - 1300, y + 300, ww, hh), tol=4), marks[0].rect)
        self.assertEqual(self.w.rect, (-1300, 300, 1600, 900))
        self.assertFalse(self.w.stale(self.rect[0]))

    def test_minimized_or_tiny_window_clears_marks(self):
        self.w.step()
        self.assertTrue(self.w.snapshot()[1])
        self.rect[0] = (0, 0, 600, 340)  # 拖得太小
        self.assertEqual(self.w.step(), 1.0)
        self.assertEqual(self.w.snapshot()[1], [])
        self.assertIsNone(self.w.rect)
        self.assertFalse(self.w.stale(None))
        self.rect[0] = None  # 最小化 / 不在前台
        self.w.step()
        self.assertEqual(self.w.snapshot()[1], [])


class FloaterPositionTest(unittest.TestCase):
    AREAS = {"primary": (0, 0, 1920, 1040), "left": (-1600, 0, 0, 860)}

    def area_of(self, x, y):
        return self.AREAS["left"] if x < 0 else self.AREAS["primary"]

    @staticmethod
    def visible(x, y):
        return -1600 <= x < 1920 and 0 <= y < 1080

    def pos(self, saved=None, dota=None):
        return initial_position(saved, 52, 16, dota, self.area_of, self.visible, (1920, 1080))

    def test_default_next_to_windowed_game(self):
        self.assertEqual(self.pos(dota=(200, 100, 1280, 720)), (200 + 1280 - 52 - 16, 100 + 216))
        x, y = self.pos(dota=(-1500, 80, 1280, 720))  # 游戏在左边的副屏上
        self.assertEqual((x, y), (-1500 + 1280 - 68, 80 + 216))

    def test_default_clamped_into_work_area(self):
        x, y = self.pos(dota=(1200, 900, 1280, 720))  # 游戏窗口一半拖出了屏幕
        self.assertEqual((x, y), (1920 - 52, 1040 - 52))

    def test_saved_position_respected_but_kept_on_screen(self):
        self.assertEqual(self.pos(saved=(100, 200), dota=(200, 100, 1280, 720)), (100, 200))
        self.assertEqual(self.pos(saved=(1880, 500)), (1920 - 52, 500))  # 中心还在屏幕上，整个挪进来
        self.assertEqual(self.pos(saved=(5000, 500)), (1920 - 52 - 16, int(1040 * 0.3)))  # 拔了副屏
        self.assertEqual(self.pos(saved=(5000, 500), dota=(200, 100, 1280, 720)), (1412, 316))

    def test_pick_text(self):
        self.assertEqual(pick_text({"win_pct": 39.0, "all_pct": 28.5, "n": 300, "hero_n": 1606, "scope": "hero"}),
                         "参考选取率：通关局 39%（全对局 28.5%，该英雄 1,606 人次）")
        self.assertEqual(pick_text({"n5_pct": 12.5, "n": 1, "hero_n": 8, "scope": "hero", "low_sample": True}),
                         "参考选取率：难度5+ 胜利构筑 12.5%（该英雄 8 条，样本少）")
        self.assertIn("全英雄", pick_text({"win_pct": 1.0, "all_pct": 2.0, "scope": "global"}))
        self.assertEqual(pick_text(None), "")


if __name__ == "__main__":
    unittest.main()
