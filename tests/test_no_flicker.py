"""游戏里「窗口弹出又关闭」的排查：前台判断防抖、助手自己的窗口算在前台、不重复显示 / 隐藏、
不在游戏里临时建窗、读屏线程的焦点宽限、外部进程不弹黑框。"""
import os
import re
import subprocess
import unittest
from types import SimpleNamespace
from unittest import mock

from midway import floater, overlay, shopscan
from midway.floater import FrontGate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FrontGateTest(unittest.TestCase):
    def test_focus_jitter_does_not_hide(self):
        g = FrontGate(hide_after=4)
        self.assertFalse(g.update(True, "dota"))
        # 前台瞬间为空（Alt+Tab、Steam 通知）、变成助手自己的窗口（点了搜索框）：都不隐藏
        for kind in ("none", "self", "none", "none", "self", "dota"):
            self.assertFalse(g.update(True, kind), kind)
        # 别的程序闪一下（不到 4 次）又回到游戏：不隐藏
        for _ in range(3):
            self.assertFalse(g.update(True, "other"))
        self.assertFalse(g.update(True, "dota"))
        self.assertEqual(g.away, 0)

    def test_really_switched_away_hides_and_comes_back_at_once(self):
        g = FrontGate(hide_after=4)
        g.update(True, "dota")
        results = [g.update(True, "other") for _ in range(5)]
        self.assertEqual(results, [False, False, False, True, True])
        self.assertTrue(g.update(True, "none"))  # 已经切走了：前台为空时保持隐藏，不会闪出来
        self.assertFalse(g.update(True, "dota"))  # 回到游戏：马上显示

    def test_game_not_running_never_hides(self):
        g = FrontGate()
        for kind in ("other", "none", "other", "other", "other", "other"):
            self.assertFalse(g.update(False, kind))
        self.assertFalse(g.front)


@unittest.skipUnless(overlay.IS_WIN, "只在 Windows 上有前台窗口")
class ForegroundKindTest(unittest.TestCase):
    def test_kinds(self):
        u = overlay._user32
        self.assertEqual(overlay.foreground_kind(0), "none")
        with mock.patch.object(overlay, "window_process", return_value="dota2.exe"):
            self.assertEqual(overlay.foreground_kind(111), "dota")
        with mock.patch.object(overlay, "window_process", return_value="pythonw.exe"), \
                mock.patch.object(overlay, "window_pid", return_value=os.getpid()):
            self.assertEqual(overlay.foreground_kind(111), "self")  # 本进程的悬浮面板（标题不含助手名）
        with mock.patch.object(overlay, "window_process", return_value="msedge.exe"), \
                mock.patch.object(overlay, "window_pid", return_value=4), \
                mock.patch.object(overlay, "window_title", return_value="迷乱奇境助手 · 详情"):
            self.assertEqual(overlay.foreground_kind(111), "self")  # 详情小窗
        with mock.patch.object(overlay, "window_process", return_value="explorer.exe"), \
                mock.patch.object(overlay, "window_pid", return_value=4), \
                mock.patch.object(overlay, "window_title", return_value="文件资源管理器"):
            self.assertEqual(overlay.foreground_kind(111), "other")
        with mock.patch.object(u, "GetForegroundWindow", return_value=0), \
                mock.patch.object(overlay, "find_dota_window", return_value=222):
            self.assertEqual(overlay.dota_focus(), (True, "none"))
            self.assertEqual(overlay.dota_state(), (True, False))  # 瞬时判断不变；防抖在 FrontGate

    def test_own_floater_window_counts_as_front(self):
        """玩家点了悬浮面板的搜索框（面板临时拿到前台）：以前被当成切出游戏，整个悬浮窗消失又出现。"""
        with mock.patch.object(overlay._user32, "GetForegroundWindow", return_value=111), \
                mock.patch.object(overlay, "window_process", return_value="pythonw.exe"), \
                mock.patch.object(overlay, "window_pid", return_value=os.getpid()), \
                mock.patch.object(overlay, "find_dota_window", return_value=222):
            self.assertEqual(overlay.dota_state(), (True, True))


class ApplyVisibilityTest(unittest.TestCase):
    """可见性没变时不重复 withdraw / deiconify；重新显示前先把位置设好。"""

    def fake(self):
        calls = []

        def win(name):
            return SimpleNamespace(
                deiconify=lambda: calls.append(f"{name}.deiconify"),
                withdraw=lambda: calls.append(f"{name}.withdraw"),
                geometry=lambda g: calls.append(f"{name}.geometry {g}"),
                update_idletasks=lambda: None)

        fl = SimpleNamespace(_hidden_user=False, _hidden_auto=False, _shown_now=True, panel_open=False,
                             root=win("root"), panel=win("panel"), _pos=(300, 200), opacity=1.0,
                             px=lambda v: int(v), _search_deactivate=lambda: None, _hide_tip=lambda: None,
                             _show_panel=lambda: calls.append("panel.show"), _render_panel=lambda: None)
        fl._visible = lambda: floater.Floater._visible(fl)
        return fl, calls

    def test_idempotent_and_positions_first(self):
        fl, calls = self.fake()
        with mock.patch.object(overlay, "make_overlay_window", return_value=None):
            floater.Floater._apply_visibility(fl)  # 本来就显示着
            self.assertEqual(calls, [])
            fl._hidden_auto = True
            floater.Floater._apply_visibility(fl)
            floater.Floater._apply_visibility(fl)  # 再调一次：不重复隐藏
            self.assertEqual(calls, ["panel.withdraw", "root.withdraw"])
            calls.clear()
            fl._hidden_auto = False
            fl.panel_open = True
            floater.Floater._apply_visibility(fl)
            floater.Floater._apply_visibility(fl)
        self.assertEqual(calls[0], f"root.geometry {floater.ICON}x{floater.ICON}+300+200")  # 先定位置
        self.assertEqual(calls[1:], ["root.deiconify", "panel.show"])


class SyncMarksJitterTest(unittest.TestCase):
    """焦点短暂离开游戏时（防抖后仍算在前台），商店框和角标不撤掉、不闪。"""

    def test_badges_stay_while_focus_jitters(self):
        hint = shopscan.Hint((100, 300, 80, 80), "s0", "纪念品0", 64.0, True)
        shop = SimpleNamespace(enabled=True, souvenir_enabled=True, pick_enabled=True, rect=(0, 0, 1920, 1080),
                               snapshot=lambda: (1, []), hint_snapshot=lambda: (1, [hint]),
                               stale=lambda r: tuple(r or ()) != (0, 0, 1920, 1080))
        shown = {}

        def fake(key):
            return SimpleNamespace(show=lambda xs, *a: shown.__setitem__(key, list(xs)), shown=lambda: 0,
                                   keep_on_top=lambda: None)

        gate = FrontGate()
        gate.update(True, "dota")
        fl = SimpleNamespace(shop=shop, marks=fake("marks"), badges=fake("badges"), _hidden_user=False,
                             _marks_state=None, _marks_raised=0.0, refresh=lambda: None,
                             root=SimpleNamespace(after=lambda *a: None), _front=gate, _dota_hwnd=777)
        rects = {777: (0, 0, 1920, 1080)}
        with mock.patch.object(overlay, "IS_WIN", True), \
                mock.patch.object(overlay, "foreground_dota", return_value=None), \
                mock.patch("midway.screencap.client_rect", side_effect=lambda h: rects.get(h)):
            floater.Floater._sync_marks(fl, {}, 1.0)
            self.assertEqual(shown["badges"], [hint])  # 前台瞬间不是 Dota：按最近的游戏窗口核对，照常显示
            for _ in range(floater.HIDE_AFTER_TICKS):
                gate.update(True, "other")
            fl._marks_state = None
            floater.Floater._sync_marks(fl, {}, 2.0)
            self.assertEqual(shown["badges"], [])  # 真的切走了：撤掉


class PoolNeverGrowsTest(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"没有图形界面：{e}")
        self.root.withdraw()
        self.addCleanup(self.root.destroy)

    def test_marks_and_badges_capped_to_prebuilt_pool(self):
        marks = floater.ShopMarks(self.root, pool=2)
        ms = [shopscan.Mark((100 + 90 * i, 100, 60, 44), "watch", f"item_{i}", f"物品{i}", []) for i in range(4)]
        marks.show(ms)
        self.assertEqual(len(marks.wins), 2)  # 不在游戏里临时建窗
        self.assertEqual(marks.shown(), 2)
        badges = floater.SouvenirBadges(self.root, "TkDefaultFont", pool=2)
        hs = [shopscan.Hint((640 + 316 * i, 318, 80, 80), f"s{i}", f"纪念品{i}", 10.0, False) for i in range(3)]
        badges.show(hs, (0, 0, 1920, 1080))
        self.assertEqual(len(badges.wins), 2)
        self.assertEqual(badges.shown(), 2)
        self.assertGreaterEqual(floater.MARK_POOL, 12)
        self.assertGreaterEqual(floater.HINT_POOL, 10)

    @unittest.skipUnless(overlay.IS_WIN, "只在 Windows 上有扩展样式")
    def test_prebuilt_windows_noactivate_toolwindow(self):
        import ctypes
        want = overlay.WS_EX_NOACTIVATE | overlay.WS_EX_TOOLWINDOW | overlay.WS_EX_TOPMOST
        for w in floater.ShopMarks(self.root, pool=1).wins + \
                floater.SouvenirBadges(self.root, "TkDefaultFont", pool=1).wins:
            ex = ctypes.windll.user32.GetWindowLongPtrW(overlay.root_hwnd(w["top"]), overlay.GWL_EXSTYLE)
            self.assertEqual(ex & want, want)
            self.assertFalse(ex & overlay.WS_EX_APPWINDOW)  # 不进任务栏


class WatcherFocusGraceTest(unittest.TestCase):
    def test_short_focus_loss_keeps_game_window(self):
        from midway.shopwatch import FOCUS_GRACE, ShopWatcher
        now = [100.0]
        w = ShopWatcher(SimpleNamespace(items={}, cn=lambda n: n, kind=lambda n: "item", recipes=lambda n: []),
                        None, log=lambda *a: None, clock=lambda: now[0])
        kinds = iter(["dota", "none", "self", "other", "none"])
        with mock.patch.object(overlay, "foreground_kind", side_effect=lambda: next(kinds)), \
                mock.patch.object(overlay, "foreground_window", return_value=777), \
                mock.patch("midway.screencap.client_rect", side_effect=lambda h: (0, 0, 1920, 1080) if h else None):
            self.assertEqual(w._dota_window(), (0, 0, 1920, 1080))
            now[0] += 0.5
            self.assertEqual(w._dota_window(), (0, 0, 1920, 1080))  # 前台瞬间为空
            now[0] += 0.5
            self.assertEqual(w._dota_window(), (0, 0, 1920, 1080))  # 点了助手自己的面板
            self.assertIsNone(w._dota_window())  # 切到别的程序：马上停
            now[0] += FOCUS_GRACE + 1
            self.assertIsNone(w._dota_window())  # 空前台太久：不再沿用


class ExternalProcessTest(unittest.TestCase):
    def test_open_window_no_console(self):
        with mock.patch.object(overlay, "_browser_exe", return_value=r"C:\x\msedge.exe"), \
                mock.patch.object(overlay.subprocess, "Popen") as p:
            self.assertEqual(overlay.open_window("http://127.0.0.1:3010/"), "msedge.exe")
        kw = p.call_args.kwargs
        self.assertEqual(kw["creationflags"], overlay.popen_flags())
        self.assertIs(kw["stdin"], subprocess.DEVNULL)
        if overlay.IS_WIN:
            self.assertTrue(overlay.popen_flags() & 0x08000000)  # CREATE_NO_WINDOW

    def test_runtime_code_has_no_other_process_calls(self):
        """运行时代码（midway/、run.py）里启动外部进程的只有 overlay.open_window，而且带 CREATE_NO_WINDOW。"""
        pat = re.compile(r"\b(subprocess\.(?:Popen|run|call|check_call|check_output)|os\.system|os\.startfile|"
                         r"os\.popen|ShellExecute\w*|WinExec)\b")
        found = []
        files = [os.path.join(ROOT, "run.py")] + [os.path.join(ROOT, "midway", f)
                                                  for f in os.listdir(os.path.join(ROOT, "midway"))
                                                  if f.endswith(".py")]
        for path in files:
            with open(path, encoding="utf-8") as f:
                for i, line in enumerate(f, 1):
                    if pat.search(line.split("#", 1)[0]):
                        found.append((os.path.basename(path), line.strip()))
        self.assertEqual([f for f, _ in found], ["overlay.py"], found)
        with open(os.path.join(ROOT, "midway", "overlay.py"), encoding="utf-8") as f:
            src = f.read()
        call = src[src.index("subprocess.Popen("):]
        self.assertIn("creationflags=popen_flags()", call[:400])

    def test_launcher_uses_pythonw(self):
        with open(os.path.join(ROOT, "启动助手.bat"), encoding="utf-8") as f:
            bat = f.read()
        self.assertIn('start "" "%MIDWAY_PYW%" run.py', bat)  # 平时用 pythonw 启动，游戏里没有黑框


if __name__ == "__main__":
    unittest.main()
