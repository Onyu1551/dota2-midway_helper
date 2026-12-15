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
