"""收不到游戏数据时的诊断：各种情况下给出的原因，以及读取进程信息（Windows）。"""
import os
import subprocess
import sys
import tempfile
import time
import unittest

from midway import diagnose, gsi
from midway.diagnose import Proc

NOW = 1_000_000.0
FLAG = "-gamestateintegration"


def launch(*options):
    return [{"account": str(i), "options": o, "has_flag": gsi.check_flag(o)["ok"], "flag": gsi.check_flag(o)}
            for i, o in enumerate(options, 1)]


def game(cmdline, started=NOW - 600, exe=None):
    return Proc(pid=10, ppid=5, name="dota2.exe", exe=exe, cmdline=cmdline, started=started)


def cfg(current=True, mtime=NOW - 3600):
    return lambda root: {"path": "x", "exists": True, "mtime": mtime, "current": current}


class DiagnoseTest(unittest.TestCase):
    def run_diag(self, procs, launch_list=(), helper_root="D:\\dota", cfg_of=None, now=NOW):
        return diagnose.diagnose(list(procs), list(launch_list), helper_root, cfg_of or cfg(), now)

    def test_game_not_running(self):
        r = self.run_diag([], launch("-novid"))
        self.assertEqual(r["state"], "no_game")
        self.assertTrue(r["notes"][0].startswith("还没收到游戏数据：Dota 2 还没打开"))
        self.assertIn("Steam 可能还没写进设置文件", r["notes"][1])
        r = self.run_diag([], launch("-gamestateintergration"))
        self.assertIn("「-gamestateintergration」，拼写不对", r["notes"][1])
        self.assertEqual(len(self.run_diag([], launch(FLAG))["notes"]), 1)  # 写对了就不多说

    def test_running_game_without_flag(self):
        r = self.run_diag([game('"D:\\x\\dota2.exe" -perfectworld')], launch("-perfectworld"))
        self.assertEqual(r["state"], "no_flag")
        self.assertIn(f"正在运行的 Dota 2 没带 {FLAG} 启动", r["notes"][0])
        # Steam 设置里有，但游戏没带上：多半是改设置前就开着游戏、或者不是从 Steam 启动的
        r = self.run_diag([game('"D:\\x\\dota2.exe" -perfectworld')], launch(f"-perfectworld {FLAG}"))
        self.assertIn("Steam 设置里已经有", r["notes"][0])
        self.assertIn("直接双击 dota2.exe", r["notes"][1])

    def test_running_game_with_wrong_flag(self):
        r = self.run_diag([game('"D:\\x\\dota2.exe" -perfectworld －gamestateintegration')], launch(FLAG))
        self.assertEqual(r["state"], "no_flag")
        self.assertIn("正在运行的 Dota 2 的启动参数里写的是「－gamestateintegration」，用了全角或中文符号", r["notes"][0])

    def test_unknown_cmdline(self):
        r = self.run_diag([game(None)], launch("-novid"))
        self.assertEqual(r["state"], "unknown")
        self.assertEqual(len(r["notes"]), 3)

    def test_game_installed_elsewhere(self):
        with tempfile.TemporaryDirectory() as d:
            real = os.path.join(d, "steam2", "steamapps", "common", "dota 2 beta")
            os.makedirs(os.path.join(real, "game", "dota"))
            exe = os.path.join(real, "game", "bin", "win64", "dota2.exe")
            other = os.path.join(d, "old", "dota 2 beta")
            r = self.run_diag([game(f'"{exe}" {FLAG}', exe=exe)], launch(FLAG), helper_root=other,
                              cfg_of=cfg(current=False))
            self.assertEqual((r["state"], r["install_to"], r["game_root"]), ("other_install", real, real))
            # 配置已经写进正在运行的游戏目录了：就不再要求写
            r = self.run_diag([game(f'"{exe}" {FLAG}', exe=exe)], launch(FLAG), helper_root=other, cfg_of=cfg())
            self.assertNotEqual(r["state"], "other_install")

    def test_cfg_missing(self):
        r = self.run_diag([game(f"x {FLAG}")], launch(FLAG), helper_root="D:\\dota", cfg_of=cfg(current=False))
        self.assertEqual((r["state"], r["install_to"]), ("cfg_missing", "D:\\dota"))

    def test_started_before_cfg(self):
        r = self.run_diag([game(f"x {FLAG}", started=NOW - 600)], launch(FLAG), cfg_of=cfg(mtime=NOW - 60))
        self.assertEqual(r["state"], "restart")
        self.assertIn("重启一次 Dota 2", r["notes"][0])

    def test_starting_and_blocked(self):
        r = self.run_diag([game(f"x {FLAG}", started=NOW - 20)], launch(FLAG), cfg_of=cfg(mtime=NOW - 3600))
        self.assertEqual(r["state"], "starting")
        r = self.run_diag([game(f"x {FLAG}", started=NOW - 600)], launch(FLAG), cfg_of=cfg(mtime=NOW - 3600))
        self.assertEqual(r["state"], "blocked")
        self.assertIn("加速器", r["notes"][1])

    def test_newest_process_is_used(self):
        old = game("x -novid", started=NOW - 5000)
        new = game(f"x {FLAG}", started=NOW - 600)
        self.assertEqual(self.run_diag([old, new], launch(FLAG))["state"], "blocked")


class PathsTest(unittest.TestCase):
    def test_game_root(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, "dota 2 beta")
            os.makedirs(os.path.join(root, "game", "dota"))
            self.assertEqual(diagnose.game_root(os.path.join(root, "game", "bin", "win64", "dota2.exe")), root)
            self.assertIsNone(diagnose.game_root(os.path.join(d, "elsewhere", "dota2.exe")))
            self.assertIsNone(diagnose.game_root(None))

    def test_cfg_info(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "game", "dota"))
            text = gsi.cfg_text(3010, "tok")
            self.assertFalse(diagnose.cfg_info(d, text)["exists"])
            gsi.install_cfg(3010, "tok", d)
            info = diagnose.cfg_info(d, text)
            self.assertTrue(info["exists"] and info["current"])
            self.assertFalse(diagnose.cfg_info(d, gsi.cfg_text(3010, "other"))["current"])

    def test_steam_configs_from_parent(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "userdata", "42", "config", "localconfig.vdf")
            os.makedirs(os.path.dirname(p))
            open(p, "w").close()
            parent = Proc(pid=5, ppid=1, name="steam.exe", exe=os.path.join(d, "steam.exe"))
            found = diagnose.steam_configs([game("x")], lookup=lambda pid: parent if pid == 5 else None)
            self.assertEqual(found, [p])
            self.assertEqual(diagnose.steam_configs([game("x")], lookup=lambda pid: None), [])
            self.assertEqual(diagnose.steam_configs([]), [])


@unittest.skipUnless(diagnose.IS_WIN, "只在 Windows 上读进程信息")
class ProcessInfoTest(unittest.TestCase):
    def test_reads_cmdline_exe_and_start_time(self):
        marker = "midway-diag-marker-7f3a"
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)", marker])
        try:
            time.sleep(0.3)
            name = os.path.basename(sys.executable)
            procs = [p for p in diagnose.processes(name) if p.pid == child.pid]
            self.assertEqual(len(procs), 1)
            p = procs[0]
            self.assertIn(marker, p.cmdline)
            self.assertEqual(os.path.normcase(p.exe), os.path.normcase(sys.executable))
            self.assertLess(abs(time.time() - p.started), 30)
            self.assertEqual(p.ppid, os.getpid())
            me = diagnose.process(os.getpid())
            self.assertEqual(me.pid, os.getpid())
            self.assertIsNone(diagnose.process(0))
        finally:
            child.kill()
            child.wait(5)

    def test_no_such_process(self):
        self.assertEqual(diagnose.processes("no-such-program-7f3a.exe"), [])


if __name__ == "__main__":
    unittest.main()
