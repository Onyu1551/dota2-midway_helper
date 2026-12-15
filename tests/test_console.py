"""无控制台运行：stdout / stderr 为 None 时的日志、挂到父终端、隐藏独占的命令行窗口、启动失败对话框、打包参数。"""
import io
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

import build_exe
import run
from midway import console, overlay, paths, runlog

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class SavedStreams(unittest.TestCase):
    """每个用例结束后恢复 sys.stdout / sys.stderr（用例里会把它们设成 None 或换成 Tee）。"""

    def setUp(self):
        self._saved = sys.stdout, sys.stderr
        self.addCleanup(self._restore)

    def _restore(self):
        for s in (sys.stdout, sys.stderr):
            if isinstance(s, runlog.Tee):
                try:
                    s._file.close()
                except (OSError, AttributeError):
                    pass
        sys.stdout, sys.stderr = self._saved


class TeeWithoutConsoleTest(SavedStreams):
    def test_none_stream_only_writes_file(self):
        with tempfile.TemporaryDirectory() as d:
            f, path = runlog.open_log(d)
            tee = runlog.Tee(None, f, threading.Lock(), {"bol": True}, home="")
            self.assertEqual(tee.write("没有命令行窗口\n"), len("没有命令行窗口\n"))
            tee.flush()
            self.assertFalse(tee.isatty())
            self.assertEqual(tee.encoding, "utf-8")
            self.assertTrue(tee.writable())
            self.assertFalse(hasattr(tee, "reconfigure"))  # run.py 用 hasattr 判断，不能抛别的异常
            print("print 也能写", file=tee)
            f.close()
            with open(path, encoding="utf-8") as r:
                text = r.read()
            self.assertIn("没有命令行窗口", text)
            self.assertIn("print 也能写", text)

    def test_prepare_output_headless_logs_everything(self):
        with tempfile.TemporaryDirectory() as d:
            sys.stdout = sys.stderr = None
            with mock.patch.object(paths, "LOG_DIR", d), mock.patch.object(console, "attach_parent") as attach:
                headless, log_path = run.prepare_output([])
                attach.assert_not_called()  # 普通双击启动：不去挂终端
                self.assertTrue(headless)
                self.assertEqual(log_path, os.path.join(d, runlog.NAME))
                print("启动信息")
                sys.stderr.write("Traceback 报错\n")
                sys.stdout.flush()
                self._restore()
            with open(log_path, encoding="utf-8") as r:
                text = r.read()
            self.assertIn("启动信息", text)
            self.assertIn("Traceback 报错", text)

    def test_prepare_output_headless_without_log_file(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = os.path.join(d, "logs")
            open(blocker, "w").close()  # 同名文件挡住，日志目录建不了
            sys.stdout = sys.stderr = None
            with mock.patch.object(paths, "LOG_DIR", blocker):
                headless, log_path = run.prepare_output([])
            self.assertTrue(headless)
            self.assertIsNone(log_path)
            self.assertIsInstance(sys.stdout, console.NullWriter)
            self.assertIsInstance(sys.stderr, console.NullWriter)
            print("丢掉也不报错")
            sys.stderr.write("x\n")

    def test_prepare_output_attaches_for_check(self):
        with tempfile.TemporaryDirectory() as d:
            sys.stdout = sys.stderr = None
            term = io.StringIO()

            def attach():
                sys.stdout = sys.stderr = term
                return True

            with mock.patch.object(paths, "LOG_DIR", d), \
                    mock.patch.object(console, "attach_parent", side_effect=attach) as m:
                headless, _ = run.prepare_output(["--check"])
                m.assert_called_once()
                self.assertFalse(headless)  # 挂上终端以后结果显示在终端里
                print("自检结果")
                self._restore()
            self.assertIn("自检结果", term.getvalue())

    def test_prepare_output_with_console_does_not_attach(self):
        with tempfile.TemporaryDirectory() as d:
            sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
            with mock.patch.object(paths, "LOG_DIR", d), mock.patch.object(console, "attach_parent") as m:
                headless, _ = run.prepare_output(["--check"])
                self._restore()
            m.assert_not_called()
            self.assertFalse(headless)


class TerminalFlagsTest(unittest.TestCase):
    def test_wants_terminal(self):
        for argv in (["--check"], ["--rebuild"], ["--update-tujian"], ["--update-stats"], ["--help"], ["-h"], ["--lan", "--no-float"]):
            self.assertTrue(console.wants_terminal(argv), argv)
        for argv in ([], ["--lan"], ["--port", "3020"], ["--minimize-console"]):
            self.assertFalse(console.wants_terminal(argv), argv)

    def test_parse_args_compat(self):
        a = run.parse_args(["--minimize-console", "--check", "--port", "3020"])
        self.assertTrue(a.minimize_console and a.check)
        self.assertEqual(a.port, 3020)
        with self.assertRaises(SystemExit), mock.patch.object(sys, "stderr", io.StringIO()):
            run.parse_args(["--没有这个参数"])

    def test_no_output(self):
        with mock.patch.object(sys, "stdout", None):
            self.assertTrue(console.no_output())
        with mock.patch.object(sys, "stdout", io.StringIO()), mock.patch.object(sys, "stderr", io.StringIO()):
            self.assertFalse(console.no_output())


@unittest.skipUnless(console.IS_WIN, "只在 Windows 上有控制台相关的系统调用")
class HideConsoleTest(unittest.TestCase):
    def setUp(self):
        self.k32, self.u32 = mock.MagicMock(), mock.MagicMock()
        p1 = mock.patch.object(console, "_kernel32", self.k32)
        p2 = mock.patch.object(console, "_user32", self.u32)
        p3 = mock.patch.object(console, "hidden", False)
        for p in (p1, p2, p3):
            p.start()
            self.addCleanup(p.stop)

    def test_own_console_is_hidden_not_minimized(self):
        self.k32.GetConsoleWindow.return_value = 0x1234
        self.k32.GetConsoleProcessList.return_value = 1  # 只有本进程（双击 run.py）
        self.assertTrue(console.own_console())
        self.assertEqual(console.hide(), "hidden")
        self.u32.ShowWindow.assert_called_once_with(0x1234, console.SW_HIDE)
        self.assertEqual(console.SW_HIDE, 0)
        self.assertTrue(console.hidden)

    def test_user_terminal_is_never_hidden(self):
        self.k32.GetConsoleWindow.return_value = 0x1234
        for n in (2, 3, 9):  # 还有 cmd / powershell / Windows Terminal 里的 shell
            self.k32.GetConsoleProcessList.return_value = n
            self.assertFalse(console.own_console())
            self.assertEqual(console.hide(), "shared")
        self.u32.ShowWindow.assert_not_called()
        self.assertFalse(console.hidden)

    def test_no_console(self):
        self.k32.GetConsoleWindow.return_value = None  # pythonw、无控制台的 exe
        self.k32.GetConsoleProcessList.return_value = 0
        self.assertFalse(console.own_console())
        self.assertEqual(console.hide(), "none")
        self.u32.ShowWindow.assert_not_called()

    def test_overlay_minimize_console_delegates(self):
        self.k32.GetConsoleWindow.return_value = 0x99
        self.k32.GetConsoleProcessList.return_value = 1
        self.assertEqual(overlay.minimize_console(), "hidden")
        self.assertTrue(overlay.own_console())
        self.u32.ShowWindow.assert_called_once_with(0x99, 0)

    def test_attach_parent(self):
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            self.k32.AttachConsole.return_value = 0  # 双击启动：父进程没有控制台
            self.assertFalse(console.attach_parent())
            self.assertIsNone(sys.stdout)
            term = io.StringIO()
            self.k32.AttachConsole.return_value = 1
            with mock.patch("midway.console.open", create=True, return_value=term) as op:
                self.assertTrue(console.attach_parent())
            self.k32.AttachConsole.assert_called_with(console.ATTACH_PARENT_PROCESS)
            self.assertEqual(op.call_args[0][0], "CONOUT$")
            self.assertEqual(op.call_args[1]["encoding"], "utf-8")
            self.assertIs(sys.stdout, term)
            self.assertIs(sys.stderr, term)
        with mock.patch.object(sys, "stdout", io.StringIO()), mock.patch.object(sys, "stderr", io.StringIO()):
            self.k32.AttachConsole.reset_mock()
            self.assertFalse(console.attach_parent())  # 本来就有输出：不动
            self.k32.AttachConsole.assert_not_called()

    def test_message_box_flags(self):
        console.message_box("出错了")
        args = self.u32.MessageBoxW.call_args[0]
        self.assertEqual(args[1], "出错了")
        self.assertEqual(args[2], console.TITLE)
        self.assertTrue(args[3] & console.MB_ICONERROR)
        console.message_box("提示", error=False)
        self.assertTrue(self.u32.MessageBoxW.call_args[0][3] & console.MB_ICONINFORMATION)


class EntryTest(unittest.TestCase):
    """run.entry：没有终端可显示时启动失败要弹对话框，不能一声不响地退出。"""

    def setUp(self):
        run.ERRORS.clear()
        self.addCleanup(run.ERRORS.clear)
        self.box = mock.patch.object(console, "message_box").start()
        self.inp = mock.patch("builtins.input").start()
        mock.patch.object(console, "own_console", return_value=False).start()
        mock.patch.object(sys, "stdout", io.StringIO()).start()  # 不把 [错误] 打到测试输出里
        self.addCleanup(mock.patch.stopall)

    def entry(self, main, headless=True, log="C:\\x\\logs\\helper.log"):
        with mock.patch.object(run, "prepare_output", return_value=(headless, log)), \
                mock.patch.object(run, "main", side_effect=main):
            return run.entry(["--lan"])

    def test_port_conflict_shows_box_with_log_path(self):
        code = self.entry(lambda *a: run.fail("端口 3010 无法使用（WinError 10048）。可能助手已经在运行了。"))
        self.assertEqual(code, 1)
        text = self.box.call_args[0][0]
        self.assertIn("端口 3010 无法使用", text)
        self.assertIn("C:\\x\\logs\\helper.log", text)

    def test_crash_shows_box_instead_of_raising(self):
        def boom(*a):
            raise RuntimeError("Tk 坏了")

        with mock.patch("traceback.print_exc"):
            self.assertEqual(self.entry(boom), 1)
        self.assertIn("Tk 坏了", self.box.call_args[0][0])

    def test_bad_args_headless(self):
        def bad(*a):
            raise SystemExit(2)

        self.assertEqual(self.entry(bad), 2)
        self.assertIn("命令行参数写错了", self.box.call_args[0][0])

    def test_help_and_success_no_box(self):
        def ok(*a):
            raise SystemExit(0)

        self.assertEqual(self.entry(ok), 0)
        self.assertEqual(self.entry(lambda *a: 0), 0)
        self.box.assert_not_called()

    def test_terminal_crash_still_raises_from_source(self):
        def boom(*a):
            raise RuntimeError("看完整报错")

        with self.assertRaises(RuntimeError):
            self.entry(boom, headless=False)
        self.box.assert_not_called()

    def test_terminal_failure_no_box(self):
        self.assertEqual(self.entry(lambda *a: run.fail("x"), headless=False), 1)
        self.box.assert_not_called()
        self.inp.assert_not_called()  # 用户自己的终端：不用按回车

    def test_own_console_pauses_unless_hidden(self):
        with mock.patch.object(console, "own_console", return_value=True), mock.patch.object(console, "hidden", False):
            self.entry(lambda *a: run.fail("x"), headless=False)
        self.inp.assert_called_once()
        self.inp.reset_mock()
        with mock.patch.object(console, "own_console", return_value=True), mock.patch.object(console, "hidden", True):
            self.entry(lambda *a: run.fail("x"), headless=False)  # 窗口已经隐藏了：不能在看不见的窗口里等回车
        self.inp.assert_not_called()


class WebWindowTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(sys, "stdout", io.StringIO())
        p.start()
        self.addCleanup(p.stop)

    def test_headless_web_window_returns_after_dialog(self):
        with mock.patch.object(overlay, "open_window", return_value="msedge.exe"), \
                mock.patch.object(console, "message_box") as box, mock.patch("time.sleep") as sleep:
            run.web_window("http://127.0.0.1:3010/", False, True)
        sleep.assert_not_called()  # 不会留下看不见、关不掉的进程
        self.assertIn("点「确定」关闭助手", box.call_args[0][0])
        self.assertIn("http://127.0.0.1:3010/", box.call_args[0][0])

    def test_headless_no_browser(self):
        with mock.patch.object(overlay, "open_window") as ow, mock.patch.object(console, "message_box") as box:
            run.web_window("http://127.0.0.1:3010/", True, True)
        ow.assert_not_called()
        box.assert_called_once()


class PackagingTest(unittest.TestCase):
    def test_build_uses_noconsole(self):
        with mock.patch.object(build_exe.subprocess, "check_call") as cc, mock.patch.object(sys, "stdout", io.StringIO()), \
                mock.patch.object(build_exe.os.path, "isfile", return_value=True):
            build_exe.build("python")
        args = cc.call_args[0][0]
        self.assertIn("--noconsole", args)
        self.assertNotIn("--console", args)

    def test_guide_describes_no_console(self):
        g = build_exe.GUIDE
        self.assertNotIn("最小化", g)
        self.assertIn("「退出」", g)
        self.assertIn("helper.log", g)
        self.assertIn("--check", g)

    def test_launcher_bat(self):
        with open(os.path.join(ROOT, "启动助手.bat"), "rb") as f:
            raw = f.read()
        raw.decode("ascii")  # cmd 按本机代码页读 .bat：只用 ASCII
        text = raw.decode("ascii")
        self.assertIn('start "" "%MIDWAY_PYW%" run.py %*', text)  # 正常启动：pythonw，没有黑框
        self.assertIn("python run.py %*", text)  # 诊断参数 / 没有 pythonw：在窗口里运行
        for flag in ("--check", "--rebuild", "--update-tujian", "--update-stats", "--no-float", "--help"):
            self.assertIn(f'"{flag}"', text)
        self.assertNotIn("--minimize-console", text)


if __name__ == "__main__":
    unittest.main()
