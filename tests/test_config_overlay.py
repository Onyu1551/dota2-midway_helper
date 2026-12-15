import json
import os
import tempfile
import unittest
from unittest import mock

from midway import config, overlay, paths


class PathsTest(unittest.TestCase):
    def test_source_run_uses_project_dir(self):
        here = os.path.join("C:\\", "proj", "midway", "paths.py")
        self.assertEqual(paths._locate(False, "C:\\py\\python.exe", None, here), ("C:\\proj", "C:\\proj"))

    def test_frozen_exe_keeps_data_next_to_exe(self):
        app, res = paths._locate(True, "D:\\Games\\MidwayHelper\\MidwayHelper.exe",
                                 "D:\\Games\\MidwayHelper\\_internal", "ignored")
        self.assertEqual(app, "D:\\Games\\MidwayHelper")  # data/、logs/ 放在 exe 旁边
        self.assertEqual(res, "D:\\Games\\MidwayHelper\\_internal")  # web/ 在打包资源里

    def test_current_run_is_not_frozen(self):
        self.assertFalse(paths.FROZEN)
        self.assertTrue(os.path.isfile(os.path.join(paths.WEB_DIR, "index.html")))


class ConfigTest(unittest.TestCase):
    def test_ensure_creates_and_keeps_extra_keys(self):
        with tempfile.TemporaryDirectory() as d:
            cfg_path = os.path.join(d, "config.json")
            with mock.patch.object(paths, "CONFIG_JSON", cfg_path), mock.patch.object(paths, "DATA_DIR", d):
                cfg = config.ensure()
                self.assertTrue(cfg["token"])
                self.assertEqual(cfg["port"], config.DEFAULT_PORT)
                cfg["floater"] = {"x": 10, "y": 20, "expanded": True}
                config.save(cfg)
                again = config.ensure(3020)
                self.assertEqual(again["token"], cfg["token"])
                self.assertEqual(again["port"], 3020)
                self.assertEqual(again["floater"], {"x": 10, "y": 20, "expanded": True})
                with open(cfg_path, encoding="utf-8") as f:
                    self.assertEqual(json.load(f)["port"], 3020)
                self.assertFalse(os.path.exists(cfg_path + ".tmp"))

    def test_broken_config_is_replaced(self):
        with tempfile.TemporaryDirectory() as d:
            cfg_path = os.path.join(d, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write("{ 坏掉的 json")
            with mock.patch.object(paths, "CONFIG_JSON", cfg_path), mock.patch.object(paths, "DATA_DIR", d):
                self.assertTrue(config.ensure()["token"])


class FloatScaleConfigTest(unittest.TestCase):
    def test_default(self):
        self.assertEqual(config.FLOAT_SCALE_DEFAULT, 1.0)
        self.assertEqual(config.float_scale(None), 1.0)
        self.assertEqual(config.float_scale({}), 1.0)
        self.assertEqual(config.float_scale({"x": 1}), 1.0)

    def test_clamp_to_range(self):
        self.assertEqual(config.clamp_float_scale(0.8), 0.8)
        self.assertEqual(config.clamp_float_scale(1.5), 1.5)
        self.assertEqual(config.clamp_float_scale(0.5), 0.8)
        self.assertEqual(config.clamp_float_scale(-3), 0.8)
        self.assertEqual(config.clamp_float_scale(9), 1.5)
        self.assertEqual(config.clamp_float_scale(1), 1.0)
        self.assertEqual(config.clamp_float_scale(1.2345), 1.23)
        self.assertEqual(config.clamp_float_scale(1.15 + 1e-12), 1.15)

    def test_invalid_values(self):
        for bad in (None, "1.2", True, False, float("nan"), float("inf"), [1.2], {"v": 1}):
            self.assertIsNone(config.clamp_float_scale(bad), bad)
            self.assertEqual(config.float_scale({"float_scale": bad}), 1.0, bad)

    def test_saved_value_read_back_clamped(self):
        self.assertEqual(config.float_scale({"float_scale": 1.35}), 1.35)
        self.assertEqual(config.float_scale({"float_scale": 3}), 1.5)  # 手改 config.json 写大了
        self.assertEqual(config.float_scale({"float_scale": 0.1}), 0.8)
        with tempfile.TemporaryDirectory() as d:
            cfg_path = os.path.join(d, "config.json")
            with mock.patch.object(paths, "CONFIG_JSON", cfg_path), mock.patch.object(paths, "DATA_DIR", d):
                config.save({"floater": {"float_scale": 1.25}})
                self.assertEqual(config.float_scale(config.load()["floater"]), 1.25)


class FloatOpacityConfigTest(unittest.TestCase):
    def test_default(self):
        self.assertEqual(config.FLOAT_OPACITY_DEFAULT, 1.0)
        self.assertEqual((config.FLOAT_OPACITY_MIN, config.FLOAT_OPACITY_MAX), (0.4, 1.0))
        self.assertEqual(config.float_opacity(None), 1.0)
        self.assertEqual(config.float_opacity({}), 1.0)
        self.assertEqual(config.float_opacity({"float_scale": 1.2}), 1.0)

    def test_clamp_to_range(self):
        self.assertEqual(config.clamp_float_opacity(0.4), 0.4)
        self.assertEqual(config.clamp_float_opacity(1), 1.0)
        self.assertEqual(config.clamp_float_opacity(0.7), 0.7)
        self.assertEqual(config.clamp_float_opacity(0.39), 0.4)
        self.assertEqual(config.clamp_float_opacity(0), 0.4)
        self.assertEqual(config.clamp_float_opacity(-1), 0.4)
        self.assertEqual(config.clamp_float_opacity(1.01), 1.0)
        self.assertEqual(config.clamp_float_opacity(80), 1.0)  # 误传百分数：按上限
        self.assertEqual(config.clamp_float_opacity(0.654), 0.65)

    def test_invalid_values(self):
        for bad in (None, "0.7", True, False, float("nan"), float("inf"), float("-inf"), [0.7], {"v": 1}):
            self.assertIsNone(config.clamp_float_opacity(bad), bad)
            self.assertEqual(config.float_opacity({"float_opacity": bad}), 1.0, bad)

    def test_saved_value_read_back_clamped(self):
        self.assertEqual(config.float_opacity({"float_opacity": 0.55}), 0.55)
        self.assertEqual(config.float_opacity({"float_opacity": 0.1}), 0.4)
        with tempfile.TemporaryDirectory() as d:
            cfg_path = os.path.join(d, "config.json")
            with mock.patch.object(paths, "CONFIG_JSON", cfg_path), mock.patch.object(paths, "DATA_DIR", d):
                config.save({"floater": {"float_opacity": 0.75}})
                self.assertEqual(config.float_opacity(config.load()["floater"]), 0.75)


class _FakeUser32:
    """记录窗口扩展样式和 SetLayeredWindowAttributes 调用，不碰真实窗口。"""

    def __init__(self, ex=0):
        self.ex = ex
        self.lwa: list[tuple] = []

    def GetWindowLongPtrW(self, hwnd, idx):
        return self.ex

    def SetWindowLongPtrW(self, hwnd, idx, v):
        self.ex = v
        return 0

    def SetLayeredWindowAttributes(self, hwnd, key, alpha, flags):
        self.lwa.append((key, alpha, flags))
        return 1

    def SetWindowPos(self, *a):
        self.pos = getattr(self, "pos", []) + [a]
        return 1

    def IsWindow(self, hwnd):
        return 1

    def SetForegroundWindow(self, hwnd):
        self.fg = hwnd
        return 1

    def GetForegroundWindow(self):
        return getattr(self, "fg", None)


class OverlayOpacityTest(unittest.TestCase):
    """透明度：alpha = round(不透明度 × 255)；抠色透明的圆标必须 LWA_COLORKEY | LWA_ALPHA 一起设；
    开关鼠标穿透不会把面板改回完全不透明。"""

    def fake(self, ex=0):
        u = _FakeUser32(ex)
        for p in (mock.patch.object(overlay, "IS_WIN", True),
                  mock.patch.object(overlay, "_user32", u, create=True),
                  mock.patch.object(overlay, "wintypes", mock.Mock(), create=True)):
            p.start()
            self.addCleanup(p.stop)
        return u

    def test_alpha_byte(self):
        self.assertEqual(overlay.alpha_byte(1.0), 255)
        self.assertEqual(overlay.alpha_byte(0.4), 102)
        self.assertEqual(overlay.alpha_byte(0.7), int(round(0.7 * 255)))
        self.assertEqual(overlay.alpha_byte(0.55), int(round(0.55 * 255)))
        self.assertEqual(overlay.alpha_byte(2), 255)
        self.assertEqual(overlay.alpha_byte(-1), 0)
        for bad in (None, "x", float("nan")):
            self.assertEqual(overlay.alpha_byte(bad), 255, bad)

    def test_layered_attrs_keeps_color_key(self):
        key = (0xff, 0x00, 0xfe)
        self.assertEqual(overlay.colorref(key), 0x00fe00ff)
        self.assertEqual(overlay.layered_attrs(0.7, key),
                         (0x00fe00ff, 178, overlay.LWA_COLORKEY | overlay.LWA_ALPHA))
        self.assertEqual(overlay.layered_attrs(1.0, key), (0x00fe00ff, 255, overlay.LWA_COLORKEY | overlay.LWA_ALPHA))
        self.assertEqual(overlay.layered_attrs(0.7), (0, 178, overlay.LWA_ALPHA))

    def test_set_opacity_icon_uses_colorkey_and_alpha(self):
        u = self.fake(overlay.WS_EX_LAYERED)  # 圆标：Tk 的 -transparentcolor 已经把它设成分层窗口
        got = overlay.set_opacity(1, 0.6, (0xff, 0x00, 0xfe))
        self.assertEqual(got, (0x00fe00ff, 153, 3))
        self.assertEqual(u.lwa[-1], (0x00fe00ff, 153, overlay.LWA_COLORKEY | overlay.LWA_ALPHA))

    def test_set_opacity_panel(self):
        u = self.fake(0)
        self.assertIsNone(overlay.set_opacity(1, 1.0))  # 普通窗口、完全不透明：不改成分层窗口
        self.assertEqual((u.ex, u.lwa), (0, []))
        overlay.set_opacity(1, 0.7)
        self.assertTrue(u.ex & overlay.WS_EX_LAYERED)
        self.assertEqual(u.lwa[-1], (0, 178, overlay.LWA_ALPHA))
        overlay.set_opacity(1, 1.0)  # 调回 100%：分层窗口按 255 重设
        self.assertEqual(u.lwa[-1], (0, 255, overlay.LWA_ALPHA))
        self.assertIsNone(overlay.set_opacity(None, 0.5))

    def test_click_through_keeps_opacity(self):
        u = self.fake(0)
        overlay.set_opacity(1, 0.7)
        overlay.set_click_through(1, True, 0.7)
        self.assertTrue(u.ex & overlay.WS_EX_TRANSPARENT)
        self.assertEqual(u.lwa[-1], (0, 178, overlay.LWA_ALPHA))  # 不是写死的 255
        overlay.set_click_through(1, False, 0.7)
        self.assertFalse(u.ex & overlay.WS_EX_TRANSPARENT)
        self.assertTrue(u.ex & overlay.WS_EX_LAYERED)
        self.assertEqual(u.lwa[-1], (0, 178, overlay.LWA_ALPHA))
        self.assertTrue(all(a == 178 for _, a, _ in u.lwa))
        # 默认不透明度 100%：和以前一样设 255
        u2 = self.fake(0)
        overlay.set_click_through(1, True)
        self.assertEqual(u2.lwa[-1], (0, 255, overlay.LWA_ALPHA))
        overlay.set_click_through(1, False)
        self.assertEqual(u2.lwa[-1], (0, 255, overlay.LWA_ALPHA))

    def test_shop_frames_stay_opaque(self):
        u = self.fake(0)
        overlay.make_frame_window(1, (0xff, 0x00, 0xfe))
        self.assertEqual(u.lwa, [(0x00fe00ff, 255, overlay.LWA_COLORKEY)])

    def test_focus_style_only_touches_noactivate(self):
        base = overlay.WS_EX_TOPMOST | overlay.WS_EX_TOOLWINDOW | overlay.WS_EX_LAYERED | overlay.WS_EX_TRANSPARENT
        ex = base | overlay.WS_EX_NOACTIVATE
        self.assertEqual(overlay.focus_style(ex, True), base)
        self.assertEqual(overlay.focus_style(base, False), ex)
        self.assertEqual(overlay.focus_style(ex, False), ex)

    def test_allow_focus_toggles_noactivate_keeps_topmost_and_opacity(self):
        """搜索框获焦：临时去掉 WS_EX_NOACTIVATE 并激活；恢复时加回。两次都重新置顶，分层属性按当前不透明度重设。"""
        style = overlay.WS_EX_NOACTIVATE | overlay.WS_EX_TOOLWINDOW | overlay.WS_EX_TOPMOST
        u = self.fake(style)
        overlay.set_opacity(7, 0.6)
        self.assertTrue(overlay.allow_focus(7, True, 0.6))
        self.assertFalse(u.ex & overlay.WS_EX_NOACTIVATE)
        self.assertTrue(u.ex & overlay.WS_EX_TOPMOST and u.ex & overlay.WS_EX_TOOLWINDOW and u.ex & overlay.WS_EX_LAYERED)
        self.assertEqual(u.fg, 7)  # 激活到前台
        self.assertEqual(u.pos[-1][2:], (0, 0, 0, 0, overlay.SWP_NOMOVE | overlay.SWP_NOSIZE | overlay.SWP_NOACTIVATE
                                         | overlay.SWP_FRAMECHANGED))
        self.assertEqual(u.lwa[-1], (0, 153, overlay.LWA_ALPHA))
        u.fg = None
        self.assertTrue(overlay.allow_focus(7, False, 0.6))
        self.assertTrue(u.ex & overlay.WS_EX_NOACTIVATE)
        self.assertIsNone(u.fg)  # 恢复时不抢前台
        self.assertEqual(len(u.pos), 2)
        self.assertEqual(u.lwa[-1], (0, 153, overlay.LWA_ALPHA))
        self.assertFalse(overlay.allow_focus(None, True))
        # 普通（非分层）窗口不设分层属性
        u2 = self.fake(overlay.WS_EX_NOACTIVATE)
        overlay.allow_focus(3, True, 1.0)
        self.assertEqual(u2.lwa, [])


class DisplayModeTest(unittest.TestCase):
    def write_video(self, steam, account, fullscreen, borderless, mtime):
        p = os.path.join(steam, "userdata", account, "570", "local", "cfg", "video.txt")
        os.makedirs(os.path.dirname(p))
        with open(p, "w", encoding="utf-8") as f:
            f.write(f'"config"\n{{\n\t"setting.fullscreen"\t\t"{fullscreen}"\n'
                    f'\t"setting.nowindowborder"\t\t"{borderless}"\n}}\n')
        os.utime(p, (mtime, mtime))

    def test_uses_most_recent_account(self):
        with tempfile.TemporaryDirectory() as steam:
            self.write_video(steam, "111", 1, 0, 1000)
            self.write_video(steam, "222", 0, 1, 2000)
            with mock.patch.object(paths, "steam_dir", return_value=steam):
                self.assertEqual(overlay.dota_display_mode(), "borderless")
            os.utime(os.path.join(steam, "userdata", "111", "570", "local", "cfg", "video.txt"), (3000, 3000))
            with mock.patch.object(paths, "steam_dir", return_value=steam):
                self.assertEqual(overlay.dota_display_mode(), "fullscreen")

    def test_missing(self):
        with tempfile.TemporaryDirectory() as steam:
            with mock.patch.object(paths, "steam_dir", return_value=steam):
                self.assertIsNone(overlay.dota_display_mode())


@unittest.skipUnless(overlay.IS_WIN, "只在 Windows 上有窗口相关的系统调用")
class WindowProcessTest(unittest.TestCase):
    def test_own_console_or_window_process(self):
        import ctypes
        import sys

        hwnd = ctypes.windll.kernel32.GetConsoleWindow() or ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            self.skipTest("没有可用的窗口")
        name = overlay.window_process(hwnd)
        if name == "dota2.exe" and not ctypes.windll.kernel32.GetConsoleWindow():
            self.skipTest("没有命令行窗口，前台正好是 Dota 2")
        self.assertTrue(name.endswith(".exe"), name)
        self.assertNotEqual(name, "dota2.exe")
        self.assertEqual(overlay.window_process(None), "")
        self.assertTrue(os.path.basename(sys.executable).lower().endswith(".exe"))

    def test_dota_state_shape(self):
        running, front = overlay.dota_state()
        self.assertIsInstance(running, bool)
        self.assertIsInstance(front, bool)
        if not running:
            self.assertFalse(front)

    def test_dota_state_by_foreground_process(self):
        u = overlay._user32
        with mock.patch.object(u, "GetForegroundWindow", return_value=111), \
                mock.patch.object(overlay, "window_process", return_value="dota2.exe"):
            self.assertEqual(overlay.dota_state(), (True, True))
        names = iter(["explorer.exe", "dota2.exe"])  # 前台是资源管理器，游戏窗口在后面
        with mock.patch.object(u, "GetForegroundWindow", return_value=111), \
                mock.patch.object(u, "FindWindowW", return_value=222), \
                mock.patch.object(overlay, "window_process", side_effect=lambda h: next(names)):
            self.assertEqual(overlay.dota_state(), (True, False))
        with mock.patch.object(u, "GetForegroundWindow", return_value=111), \
                mock.patch.object(u, "FindWindowW", return_value=None), \
                mock.patch.object(overlay, "window_process", return_value="explorer.exe"):
            self.assertEqual(overlay.dota_state(), (False, False))  # 没开游戏：不隐藏


if __name__ == "__main__":
    unittest.main()
