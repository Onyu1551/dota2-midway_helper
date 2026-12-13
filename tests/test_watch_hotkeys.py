import json
import os
import tempfile
import unittest

from midway import hotkeys
from midway.watchlist import MAX_PER_HERO, Watchlist


class WatchlistTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "sub", "watch.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_remove_order_and_persist(self):
        w = Watchlist(self.path, log=lambda m: None)
        self.assertTrue(w.set("legion_commander", "item_a", True))
        self.assertTrue(w.set("legion_commander", "item_b", True))
        self.assertTrue(w.set("legion_commander", "item_a", True))  # 再关注一次排到最前
        self.assertEqual(w.get("legion_commander"), ["item_a", "item_b"])
        self.assertEqual(w.get("axe"), [])
        self.assertEqual(Watchlist(self.path).get("legion_commander"), ["item_a", "item_b"])
        w.set("legion_commander", "item_a", False)
        w.set("legion_commander", "item_b", False)
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["heroes"], {})

    def test_limits_and_validation(self):
        w = Watchlist(self.path, log=lambda m: None)
        for i in range(MAX_PER_HERO + 3):
            w.set("axe", f"item_{i}", True)
        self.assertEqual(len(w.get("axe")), MAX_PER_HERO)
        self.assertEqual(w.get("axe")[0], f"item_{MAX_PER_HERO + 2}")
        self.assertFalse(w.set("../x", "item_a", True))
        self.assertFalse(w.set("axe", "<script>", True))
        self.assertFalse(w.set("axe", 5, True))

    def test_bad_file_ignored(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, "w", encoding="utf-8") as f:
            f.write('{"heroes": {"axe": ["item_a", 3, "item_a", "bad name"], "BAD": ["item_b"]}}')
        self.assertEqual(Watchlist(self.path).get("axe"), ["item_a"])
        self.assertEqual(Watchlist(self.path).get("BAD"), [])


class HotkeyParseTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(hotkeys.parse("ctrl+alt+f9"), (hotkeys.MOD_CONTROL | hotkeys.MOD_ALT, 0x78))
        self.assertEqual(hotkeys.parse(" Ctrl + Shift + K "), (hotkeys.MOD_CONTROL | hotkeys.MOD_SHIFT, ord("K")))
        self.assertEqual(hotkeys.parse("alt+f24"), (hotkeys.MOD_ALT, 0x87))
        for bad in ("f9", "ctrl+alt", "ctrl+alt+f25", "ctrl+alt+f9+f10", "ctrl+space", "", None):
            self.assertIsNone(hotkeys.parse(bad), bad)

    @unittest.skipUnless(hotkeys.IS_WIN, "只在 Windows 上注册全局快捷键")
    def test_message_loop_delivers_hotkey(self):
        import ctypes
        import time

        # 用不常见的组合，避免和正在运行的助手或其他程序冲突；不模拟真实按键，直接往线程队列里放 WM_HOTKEY
        hk = hotkeys.Hotkeys({"toggle": "ctrl+alt+shift+f24", "hide": "ctrl+alt+shift+f23",
                              "click_through": "ctrl+alt+shift+f22"}, log=lambda m: None)
        try:
            self.assertTrue(hk._thread_id)
            ids = [i for i, name in enumerate(hk.specs, start=1) if name == "hide"]
            if not hk.status["hide"]["ok"]:
                self.skipTest("测试用的组合键被占用")
            ctypes.windll.user32.PostThreadMessageW(hk._thread_id, hotkeys.WM_HOTKEY, ids[0], 0)
            for _ in range(50):
                got = hk.take()
                if got:
                    break
                time.sleep(0.02)
            self.assertEqual(got, ["hide"])
        finally:
            hk.close()

    def test_pretty_and_defaults(self):
        self.assertEqual(hotkeys.pretty("ctrl+alt+f10"), "Ctrl+Alt+F10")
        self.assertEqual(hotkeys.pretty("ctrl+shift+k"), "Ctrl+Shift+K")
        for spec in hotkeys.DEFAULTS.values():
            self.assertIsNotNone(hotkeys.parse(spec))
        self.assertEqual(set(hotkeys.DEFAULTS), set(hotkeys.LABELS))


if __name__ == "__main__":
    unittest.main()
