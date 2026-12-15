"""图鉴：内置兜底、坏文件降级、后台更新与热重载、POST /api/update-tujian、exe 版提示文案、打包参数。
全部用假的下载函数，不联网。"""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

import build_exe
from midway import advisor, paths, server, tujian
from tests.test_advisor import GAMEDATA, TUJIAN, state

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def tj(built: str, label: str = "伤害", fetched: str = "2026-12-01 00:00:00") -> dict:
    """一份最小的合法图鉴（trim 之后的格式），label 用来区分内容。"""
    d = json.loads(json.dumps(TUJIAN))
    d["heroes"][0]["augments"][0]["rows"][0]["label"] = label
    d.update(source=tujian.SITE, version="v1", built=built, fetched_at=fetched, game_version="7034")
    return d


def write(path: str, obj) -> str:
    with open(path, "w", encoding="utf-8") as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False))
    return path


class BundledFallbackFileTest(unittest.TestCase):
    """仓库里的 midway/tujian_fallback.json 本身。"""

    def test_bundled_file_is_valid_and_compact(self):
        self.assertTrue(paths.TUJIAN_FALLBACK_JSON.endswith(os.path.join("midway", "tujian_fallback.json")))
        with open(paths.TUJIAN_FALLBACK_JSON, encoding="utf-8") as f:
            raw = f.read()
        data = tujian.validate(json.loads(raw))
        self.assertEqual(data["source"], "https://miluantujian.com/")
        self.assertRegex(data["built"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertGreaterEqual(len(data["heroes"]), 31)
        self.assertNotIn("origin", data)
        self.assertNotIn("\n", raw)  # 紧凑 JSON
        self.assertLess(len(raw.encode("utf-8")), 400 * 1024)
        for bad in (":\\", "Users", "Administrator"):  # 不带本机路径
            self.assertNotIn(bad, raw)

    def test_bundled_file_drives_advice(self):
        data = tujian.load(path=os.path.join(ROOT, "nope", "tujian.json"), raw_path=os.path.join(ROOT, "nope", "x.js"),
                           log=lambda *a: None)
        self.assertEqual(data["origin"], "bundled")
        cat = advisor.Catalog({"items": {}, "heroes": {}}, data)
        self.assertEqual(len(cat.heroes), len(data["heroes"]))
        self.assertTrue(cat.aug_index)


class LoadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        self.local = os.path.join(d, "tujian.json")
        self.raw = os.path.join(d, "raw.js")
        self.fallback = os.path.join(d, "fallback.json")
        self.logs = []

    def load(self, **kw):
        return tujian.load(path=self.local, raw_path=self.raw, fallback=self.fallback, log=self.logs.append, **kw)

    def test_missing_local_uses_bundled_without_network(self):
        write(self.fallback, tj("2026-12-14"))
        with mock.patch.object(tujian, "download", side_effect=AssertionError("不应联网")):
            data = self.load()
        self.assertEqual((data["origin"], data["built"]), ("bundled", "2026-12-14"))
        self.assertEqual(self.logs, [])

    def test_valid_local_preferred(self):
        write(self.fallback, tj("2026-12-14", "旧"))
        write(self.local, tj("2026-12-14", "新"))  # 同一天：优先本地下载的
        data = self.load()
        self.assertEqual(data["origin"], "local")
        self.assertEqual(data["heroes"][0]["augments"][0]["rows"][0]["label"], "新")
        write(self.local, tj("2026-12-20"))
        self.assertEqual(self.load()["built"], "2026-12-20")

    def test_bundled_newer_than_stale_local(self):
        write(self.local, tj("2026-11-01"))
        write(self.fallback, tj("2026-12-14"))  # 升级了程序、data/ 是从旧版复制的
        self.assertEqual(self.load()["origin"], "bundled")

    def test_broken_local_degrades_to_bundled(self):
        write(self.fallback, tj("2026-12-14"))
        for bad in ("{not json", json.dumps({"heroes": []}), json.dumps([1, 2]), json.dumps({"heroes": [{}], "items": {}})):
            with self.subTest(bad=bad[:20]):
                self.logs.clear()
                write(self.local, bad)
                data = self.load()
                self.assertEqual(data["origin"], "bundled")
                self.assertTrue(any("读不了" in x for x in self.logs))

    def test_broken_bundled_and_no_local(self):
        write(self.fallback, "garbage")
        self.assertIsNone(self.load())
        with mock.patch.object(tujian, "update", side_effect=tujian.TujianError("下载图鉴数据失败：timed out")):
            self.assertIsNone(self.load(auto_fetch=True))
        self.assertTrue(any("更新图鉴" in x for x in self.logs))

    def test_validate(self):
        tujian.validate(tj("2026-12-14"))
        for bad in (None, {}, {"heroes": [{"id": "x"}]}, {"heroes": [{"id": 1}], "items": {"a": {}}},
                    dict(tj("x"), built=5)):
            with self.subTest(bad=bad), self.assertRaises(tujian.TujianError):
                tujian.validate(bad)

    def test_save_is_atomic_and_strips_origin(self):
        tujian.save(dict(tj("2026-12-14"), origin="local"), "js", path=self.local, raw_path=self.raw)
        with open(self.local, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertNotIn("origin", saved)
        self.assertEqual(saved["built"], "2026-12-14")
        self.assertEqual(sorted(os.listdir(self.tmp.name)), ["raw.js", "tujian.json"])  # 没留下临时文件

    def test_dumps_compact(self):
        text = tujian.dumps_compact(dict(tj("2026-12-14"), origin="bundled"))
        self.assertNotIn("origin", text)
        self.assertNotIn(": ", text)
        self.assertEqual(json.loads(text)["source"], tujian.SITE)


class HintTest(unittest.TestCase):
    def test_frozen_exe_hint_has_no_python(self):
        h = tujian.update_hint(True)
        self.assertNotIn("python", h.lower())
        self.assertIn("更新图鉴", h)
        self.assertIn("MidwayHelper.exe --update-tujian", h)
        self.assertIn("python run.py --update-tujian", tujian.update_hint(False))

    def test_hint_follows_sys_frozen(self):
        with mock.patch.object(sys, "frozen", True, create=True):
            self.assertNotIn("python", tujian.update_hint())
        if not getattr(sys, "frozen", False):
            self.assertIn("python run.py", tujian.update_hint())

    def test_missing_tujian_note_in_exe(self):
        app = server.App(advisor.Catalog(GAMEDATA, None), "T", log=lambda *a: None)
        with mock.patch.object(sys, "frozen", True, create=True):
            notes = app.advice()["status"]["notes"]
        note = [n for n in notes if "缺少图鉴数据" in n]
        self.assertEqual(len(note), 1)
        self.assertNotIn("python", note[0])
        self.assertIn("「更新图鉴」", note[0])
        st = app.advice()["status"]["tujian"]
        self.assertEqual((st["built"], st["label"]), (None, "缺失"))

    def test_no_python_hint_left_in_runtime_messages(self):
        for name in ("server.py", "tujian.py"):
            with open(os.path.join(ROOT, "midway", name), encoding="utf-8") as f:
                src = f.read()
            self.assertNotIn("（运行 python run.py --update-tujian 获取）", src)


class FakeFetch:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        r = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(r, Exception):
            raise r
        return r, "data.js"


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "tujian.json")
        self.cur = dict(tj("2026-12-14", "旧"), origin="bundled")
        self.applied = []
        self.logs = []

    def apply(self, data):
        self.applied.append(data)
        self.cur = data

    def make(self, fetcher, **kw):
        saver = lambda data, text: tujian.save(data, None, path=self.path)  # noqa: E731
        return tujian.Updater(current=lambda: self.cur, apply=self.apply, log=self.logs.append, fetcher=fetcher,
                              saver=saver, path=self.path, **kw)

    def test_new_data_written_and_applied(self):
        up = self.make(FakeFetch(tj("2026-12-20", "新")))
        self.assertTrue(up.due())  # 还没有 data/tujian.json
        res = up.check()
        self.assertEqual((res["ok"], res["updated"], res["built"], res["origin"]), (True, True, "2026-12-20", "local"))
        self.assertEqual(res["message"], "图鉴已更新（日期 2026-12-20）")
        self.assertEqual(self.applied[-1]["origin"], "local")
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["built"], "2026-12-20")
        self.assertFalse(up.due())  # 刚写入，24 小时内不再下载
        res = up.check()
        self.assertEqual((res["updated"], res["message"]), (False, "图鉴已是最新（日期 2026-12-20）"))
        self.assertEqual(len(self.applied), 1)

    def test_same_content_switches_bundled_to_synced(self):
        up = self.make(FakeFetch(tj("2026-12-14", "旧", fetched="2026-12-16 10:00:00")))
        res = up.check()
        self.assertEqual((res["ok"], res["updated"]), (True, False))
        self.assertIn("已是最新", res["message"])
        self.assertEqual(self.cur["origin"], "local")  # 详情页显示「已同步」

    def test_older_remote_not_applied(self):
        self.cur = dict(tj("2026-12-14"), origin="bundled")
        res = self.make(FakeFetch(tj("2026-12-01"))).check()
        self.assertEqual((res["ok"], res["updated"]), (True, False))
        self.assertEqual(self.applied, [])

    def test_failure_keeps_current(self):
        res = self.make(FakeFetch(tujian.TujianError("下载图鉴数据失败：timed out"))).check()
        self.assertEqual((res["ok"], res["updated"], res["built"]), (False, False, "2026-12-14"))
        self.assertIn("timed out", res["message"])
        self.assertIn("内置兜底", res["message"])
        self.assertEqual(self.applied, [])
        self.assertFalse(os.path.exists(self.path))

    def test_save_error_still_applies(self):
        def saver(data, text):
            raise OSError("read-only")
        up = tujian.Updater(current=lambda: self.cur, apply=self.apply, log=self.logs.append,
                            fetcher=FakeFetch(tj("2026-12-20")), saver=saver, path=self.path)
        self.assertTrue(up.check()["updated"])
        self.assertTrue(any("存不下来" in x for x in self.logs))

    def test_retry_with_backoff_then_success(self):
        fetch = FakeFetch(tujian.TujianError("a"), tujian.TujianError("b"), tj("2026-12-20"))
        up = self.make(fetch, backoff=(0.01, 0.01))
        res = up.check_with_retry()
        self.assertEqual((res["ok"], fetch.calls), (True, 3))
        self.assertEqual(sum("重试" in x for x in self.logs), 2)

    def test_retry_gives_up_quietly(self):
        fetch = FakeFetch(tujian.TujianError("down"))
        res = self.make(fetch, backoff=(0.01, 0.01)).check_with_retry()
        self.assertEqual((res["ok"], fetch.calls), (False, 3))  # 第一次 + 重试 2 次

    def test_busy_while_another_check_runs(self):
        gate, entered = threading.Event(), threading.Event()

        def slow():
            entered.set()
            gate.wait(5)
            return tj("2026-12-20"), None
        up = self.make(slow)
        t = threading.Thread(target=up.check)
        t.start()
        entered.wait(5)
        res = up.check()
        gate.set()
        t.join(5)
        self.assertTrue(res["busy"])
        self.assertIn("正在更新", res["message"])

    def test_due_after_interval(self):
        now = [time.time()]
        up = self.make(FakeFetch(tj("2026-12-20")), clock=lambda: now[0])
        up.check()
        self.assertFalse(up.due())
        now[0] += tujian.CHECK_INTERVAL + 1
        self.assertTrue(up.due())

    def test_background_thread_does_not_block_and_hot_reloads(self):
        fetch = FakeFetch(tujian.TujianError("first"), tj("2026-12-20", "新"))
        up = self.make(fetch, backoff=(0.01,))
        stop = threading.Event()
        t0 = time.monotonic()
        th = up.start(stop, first_delay=0.01)
        self.assertLess(time.monotonic() - t0, 0.5)  # 立即返回，不阻塞启动
        deadline = time.monotonic() + 5
        while not self.applied and time.monotonic() < deadline:
            time.sleep(0.01)
        stop.set()
        th.join(5)
        self.assertEqual(self.applied[-1]["built"], "2026-12-20")
        self.assertEqual(fetch.calls, 2)


class HotReloadTest(unittest.TestCase):
    def setUp(self):
        self.cat = advisor.Catalog(GAMEDATA, dict(tj("2026-12-14", "旧伤害"), origin="bundled"))
        self.app = server.App(self.cat, "T", meta={"tujian_built": "2026-12-14"}, log=lambda *a: None)
        self.st = state("item_a", hero="npc_dota_hero_x")

    def test_reload_replaces_catalog_in_place(self):
        before = json.dumps(advisor.analyze(self.cat, self.st), ensure_ascii=False)
        self.assertIn("旧伤害", before)
        v, rev, meta = self.app.version, self.cat.meta_rev, self.cat.meta
        new = tj("2026-12-20", "新伤害")
        new["heroes"].append(dict(new["heroes"][0], id="hero_y", npc="npc_dota_hero_y", dc="", cn="新英雄"))
        self.app.reload_tujian(dict(new, origin="local"))
        self.assertIs(self.app.cat, self.cat)  # 原地替换，别处拿着的引用照样有效
        self.assertIs(self.cat.meta, meta)
        self.assertGreater(self.app.version, v)
        self.assertEqual(self.cat.meta_rev, rev + 1)
        after = json.dumps(advisor.analyze(self.cat, self.st), ensure_ascii=False)
        self.assertIn("新伤害", after)
        self.assertNotIn("旧伤害", after)
        self.assertIn("hero_y", self.cat.heroes)
        self.assertEqual(self.app.meta["tujian_built"], "2026-12-20")
        st = self.app.advice()["status"]["tujian"]
        self.assertEqual((st["built"], st["origin"], st["label"]), ("2026-12-20", "local", "已同步"))
        self.assertIn("hero_y", [h["id"] for h in self.app.catalog_payload()["heroes"]])

    def test_updater_wired_to_app(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        up = tujian.Updater(current=lambda: self.app.cat.tujian, apply=self.app.reload_tujian, log=lambda *a: None,
                            fetcher=FakeFetch(tj("2026-12-20", "新伤害")),
                            saver=lambda d, t: tujian.save(d, None, path=os.path.join(tmp.name, "t.json")),
                            path=os.path.join(tmp.name, "t.json"))
        self.assertEqual(self.app.update_tujian()["message"], "这次运行没有打开图鉴在线更新")
        self.app.tujian_updater = up
        res = self.app.update_tujian()
        self.assertEqual((res["ok"], res["updated"], res["built"]), (True, True, "2026-12-20"))
        self.app.manual = {"enabled": True, "hero": "hero_x", "gold": 0, "items": ["item_a"]}
        self.assertIn("新伤害", json.dumps(self.app.advice(), ensure_ascii=False))
        self.assertTrue(self.app.advice()["status"]["tujian"]["updater"])


class UpdateTujianEndpointTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._log_patch = mock.patch.object(paths, "LOG_DIR", cls._tmp.name)
        cls._log_patch.start()
        cls.app = server.App(advisor.Catalog(GAMEDATA, TUJIAN), "T", log=lambda *a: None)
        cls.httpd, cls.stop = server.serve(cls.app, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.stop.set()
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls._log_patch.stop()
        cls._tmp.cleanup()

    def post(self, body=b"{}", ctype="application/json"):
        req = urllib.request.Request(self.base + "/api/update-tujian", data=body, method="POST",
                                     headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_local_request_runs_update(self):
        calls = []
        msg = {"ok": True, "updated": True, "busy": False, "built": "2026-12-20", "origin": "local",
               "message": "图鉴已更新（日期 2026-12-20）"}

        class Stub:
            def check(self):
                calls.append(1)
                return msg

        self.app.tujian_updater = Stub()
        try:
            self.assertEqual(self.post(), (200, msg))
            self.assertEqual(self.post(b"")[0], 200)  # 空请求体也行
            self.assertEqual(self.post(ctype="text/plain")[0], 415)  # 跨站表单 / 纯文本提交不行
            self.assertEqual(len(calls), 2)
        finally:
            self.app.tujian_updater = None
        code, body = self.post()
        self.assertEqual((code, body["ok"], body["updated"]), (200, False, False))

    def test_non_local_request_is_blocked(self):
        calls = []
        self.app.tujian_updater = mock.Mock(check=lambda: calls.append(1))
        try:
            with mock.patch.object(self.httpd.RequestHandlerClass, "_is_local", lambda self: False):
                code, body = self.post()
        finally:
            self.app.tujian_updater = None
        self.assertEqual((code, body["error"]), (403, "only local"))
        self.assertEqual(calls, [])

    def test_frontend_has_button(self):
        with urllib.request.urlopen(self.base + "/static/app.js", timeout=5) as r:
            js = r.read().decode("utf-8")
        self.assertIn("/api/update-tujian", js)
        self.assertIn("更新图鉴", js)
        self.assertIn("btn-stats", js)
        with urllib.request.urlopen(self.base + "/static/style.css", timeout=5) as r:
            self.assertIn(".tj-status", r.read().decode("utf-8"))


class PackagingTest(unittest.TestCase):
    def test_build_bundles_tujian_fallback(self):
        with mock.patch.object(build_exe.subprocess, "check_call") as cc, mock.patch.object(sys, "stdout", io.StringIO()), \
                mock.patch.object(build_exe.os.path, "isfile", return_value=True):
            build_exe.build("python")
        args = cc.call_args[0][0]
        datas = [args[i + 1] for i, a in enumerate(args) if a == "--add-data"]
        self.assertIn(f"{build_exe.TUJIAN_FALLBACK}{os.pathsep}midway", datas)
        self.assertIn(f"{build_exe.META_STATS}{os.pathsep}midway", datas)
        self.assertTrue(os.path.isfile(build_exe.TUJIAN_FALLBACK))

    def test_build_refuses_without_fallback(self):
        real = os.path.isfile
        with mock.patch.object(build_exe.subprocess, "check_call") as cc, \
                mock.patch.object(build_exe.os.path, "isfile", side_effect=lambda p: p != build_exe.TUJIAN_FALLBACK and real(p)):
            with self.assertRaises(SystemExit):
                build_exe.build("python")
        cc.assert_not_called()

    def test_guide_mentions_tujian(self):
        g = build_exe.GUIDE
        self.assertIn("miluantujian.com", g)
        self.assertIn("更新图鉴", g)
        self.assertIn("MidwayHelper.exe --update-tujian", g)
        self.assertNotIn("python run.py", g)


if __name__ == "__main__":
    unittest.main()
