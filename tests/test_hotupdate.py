"""选取率参考的每日热更新：严格校验、缓存和内置版择优、损坏兜底、多源回退、24 小时冷却、原子落盘、内存热替换，
以及 POST /api/update-stats。全部用假的下载函数，不联网。"""
import io
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from midway import advisor, metastats, paths, server
from tests.test_advisor import TUJIAN, game_rules_data
from tests.test_metastats import META, toy_builds, toy_runs

URLS = (("jsDelivr", "https://cdn.example/meta_stats.json"), ("GitHub", "https://raw.example/meta_stats.json"))
OLD = "2026-12-15T04:10:00+08:00"
NEW = "2026-12-16T04:12:00+08:00"


def big_data(when: str = OLD, win_d: float = 100.0) -> dict:
    """能通过严格校验的数据：玩具样本 + 补足到 31 位英雄、600 局。win_d 是英雄甲带 item_d 的通关局选取率。"""
    data = json.loads(metastats.dumps(metastats.summarize(toy_runs(), toy_builds(), game_rules_data(), TUJIAN,
                                                          json.loads(json.dumps(META)), min_picks=1, min_generic=1)))
    for i in range(metastats.MIN_HEROES - len(data["heroes"])):
        data["heroes"][f"npc_dota_hero_dummy{i}"] = {"cn": "占位", "n": 1, "wins": 0, "share": 0.1, "match_rate": 0.2,
                                                     "clear": 0.0, "n5": 0, "items": {}, "souvenirs": {}, "augments": {}}
    data["meta"]["steam"]["matches"] = 600
    data["meta"].update(generated_at=when, date=when[:10], generated=when[:10])
    data["heroes"]["npc_dota_hero_x"]["items"]["item_d"][0] = win_d
    return data


def raw(data) -> bytes:
    return metastats.dumps(data).encode("utf-8")


class FakeNet:
    """按 URL 返回字节或抛异常；记下访问过哪些 URL。"""

    def __init__(self, **by_name):
        self.by_url = {url: by_name.get(name, urllib.error.URLError("offline")) for name, url in URLS}
        self.calls = []

    def __call__(self, req, timeout=None):
        url = req.full_url if isinstance(req, urllib.request.Request) else req
        self.calls.append((url, timeout, dict(req.header_items())))
        v = self.by_url[url]
        if isinstance(v, BaseException):
            raise v
        return io.BytesIO(v)


class ValidateTest(unittest.TestCase):
    def test_good_data_passes(self):
        metastats.validate(big_data())
        self.assertEqual(metastats.version_key(big_data(NEW)).isoformat(), NEW)
        self.assertGreater(metastats.version_key(big_data(NEW)), metastats.version_key(big_data(OLD)))
        self.assertEqual(metastats.data_date(big_data(NEW)), "2026-12-16")

    def test_rejects_bad_data(self):
        def broken(fn):
            d = big_data()
            fn(d)
            return d

        cases = {
            "schema": broken(lambda d: d.update(schema=2)),
            "英雄": broken(lambda d: d["heroes"].pop("npc_dota_hero_dummy0")),
            "局": broken(lambda d: d["meta"]["steam"].update(matches=499)),
            "生成时间": broken(lambda d: [d["meta"].pop(k) for k in ("generated_at", "date", "generated", "sampled")]),
            "fields": broken(lambda d: d.update(fields={"item": ["n"]})),
            "item_d": broken(lambda d: d["heroes"]["npc_dota_hero_x"]["items"].update(item_d=[1, "x", 2])),
            "global": broken(lambda d: d.pop("global")),
            "英雄键": broken(lambda d: d["heroes"].update(oops={})),
            "n": broken(lambda d: d["heroes"]["npc_dota_hero_x"].update(n=-1)),
        }
        for why, d in cases.items():
            with self.assertRaises(ValueError, msg=why) as cm:
                metastats.validate(d)
            self.assertTrue(str(cm.exception), why)
        for bad in (None, [], "x", {"schema": 1}):
            with self.assertRaises(ValueError):
                metastats.validate(bad)

    def test_bundled_file_passes_strict_check(self):
        with open(paths.META_STATS_JSON, encoding="utf-8") as f:
            metastats.validate(json.load(f))  # 内置版也要能当热更新数据用（31 位英雄、5,000 局）

    def test_old_files_without_generated_at_still_order_by_date(self):
        a = {"meta": {"generated": "2026-12-15"}}
        b = {"meta": {"sampled": "2026-12-14"}}
        self.assertGreater(metastats.version_key(a), metastats.version_key(b))
        self.assertGreater(metastats.version_key(big_data(OLD)), metastats.version_key(a))  # 同一天 04:10 比 0 点新
        self.assertEqual(metastats.version_key(None), metastats.version_key({}))


class LoadPriorityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = os.path.join(self.tmp.name, "data", "meta_stats.json")
        self.bundled = os.path.join(self.tmp.name, "midway", "meta_stats.json")
        for p in (self.cache, self.bundled):
            os.makedirs(os.path.dirname(p))
        mock.patch.object(paths, "META_STATS_CACHE", self.cache).start()
        mock.patch.object(paths, "META_STATS_JSON", self.bundled).start()
        self.addCleanup(mock.patch.stopall)

    def put(self, path, data):
        with open(path, "wb") as f:
            f.write(data if isinstance(data, bytes) else raw(data))

    def test_newer_cache_wins(self):
        self.put(self.bundled, big_data(OLD, 10))
        self.put(self.cache, big_data(NEW, 20))
        ms = metastats.load()
        self.assertEqual((ms.origin, ms.date()), ("cache", "2026-12-16"))
        self.assertEqual(ms.item("npc_dota_hero_x", "item_d")["win_pct"], 20)
        self.assertEqual(ms.info()["origin"], "cache")

    def test_newer_bundled_wins_after_upgrade(self):
        # 装了新版本：内置的比 data/ 里旧的下载缓存新，不能被旧缓存盖掉
        self.put(self.bundled, big_data(NEW, 10))
        self.put(self.cache, big_data(OLD, 20))
        ms = metastats.load()
        self.assertEqual((ms.origin, ms.date()), ("bundled", "2026-12-16"))
        self.assertEqual(ms.item("npc_dota_hero_x", "item_d")["win_pct"], 10)

    def test_same_version_prefers_cache(self):
        self.put(self.bundled, big_data(NEW, 10))
        self.put(self.cache, big_data(NEW, 30))
        self.assertEqual(metastats.load().item("npc_dota_hero_x", "item_d")["win_pct"], 30)

    def test_broken_or_invalid_cache_falls_back_to_bundled(self):
        self.put(self.bundled, big_data(OLD, 10))
        small = big_data(NEW, 20)
        small["heroes"] = {"npc_dota_hero_x": small["heroes"]["npc_dota_hero_x"]}  # 旧格式 / 不完整：严格校验不过
        for bad in (b"{\"schema\":1, broken", b"", raw(small)):
            self.put(self.cache, bad)
            logs = []
            ms = metastats.load(log=logs.append)
            self.assertEqual(ms.origin, "bundled")
            self.assertEqual(ms.item("npc_dota_hero_x", "item_d")["win_pct"], 10)
            self.assertEqual(len(logs), 1)
            self.assertIn("改用内置数据", logs[0])

    def test_only_cache_or_nothing(self):
        self.put(self.cache, big_data(NEW))
        self.assertEqual(metastats.load().origin, "cache")  # 内置版缺了也能用下载的
        os.remove(self.cache)
        logs = []
        self.assertFalse(metastats.load(log=logs.append))
        self.assertEqual(logs, [])  # 两份都没有：不提示，不显示选取率


class FetchTest(unittest.TestCase):
    def test_first_source_ok(self):
        net = FakeNet(jsDelivr=raw(big_data(NEW)))
        data, src, body = metastats.fetch_remote(URLS, timeout=15, opener=net)
        self.assertEqual((src, metastats.data_date(data)), ("jsDelivr", "2026-12-16"))
        self.assertEqual(len(net.calls), 1)
        url, timeout, headers = net.calls[0]
        self.assertEqual(timeout, 15)
        self.assertTrue(headers["User-agent"].startswith("MidwayHelper/"))
        self.assertEqual(body, raw(big_data(NEW)))

    def test_falls_back_to_second_source(self):
        for first in (urllib.error.URLError("timed out"), urllib.error.HTTPError(URLS[0][1], 404, "nf", {}, None),
                      TimeoutError(), b"<html>not json</html>", raw(dict(big_data(NEW), schema=9))):
            net = FakeNet(jsDelivr=first, GitHub=raw(big_data(NEW)))
            _, src, _ = metastats.fetch_remote(URLS, opener=net)
            self.assertEqual(src, "GitHub", first)
            self.assertEqual([c[0] for c in net.calls], [u for _, u in URLS])

    def test_all_sources_fail(self):
        net = FakeNet(GitHub=urllib.error.HTTPError(URLS[1][1], 404, "nf", {}, None))
        with self.assertRaises(metastats.UpdateError) as cm:
            metastats.fetch_remote(URLS, opener=net)
        self.assertIn("jsDelivr", str(cm.exception))
        self.assertIn("HTTP 404", str(cm.exception))

    def test_default_sources(self):
        self.assertEqual([n for n, _ in metastats.REMOTE_URLS], ["jsDelivr", "GitHub"])
        self.assertTrue(metastats.REMOTE_URLS[0][1].startswith("https://cdn.jsdelivr.net/gh/Onyu1551/dota2-midway_helper@data/"))
        self.assertTrue(metastats.REMOTE_URLS[1][1].startswith("https://raw.githubusercontent.com/Onyu1551/dota2-midway_helper/data/"))
        self.assertEqual(metastats.FETCH_TIMEOUT, 15)
        self.assertEqual(metastats.CHECK_INTERVAL, 24 * 3600)
        self.assertEqual(paths.META_STATS_CACHE, os.path.join(paths.DATA_DIR, "meta_stats.json"))


class AtomicWriteTest(unittest.TestCase):
    def test_replace_and_no_leftovers(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "sub", "meta_stats.json")
            metastats.write_atomic(p, b"one")
            metastats.write_atomic(p, b"two")
            with open(p, "rb") as f:
                self.assertEqual(f.read(), b"two")
            self.assertEqual(os.listdir(os.path.dirname(p)), ["meta_stats.json"])

    def test_failed_replace_keeps_old_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "meta_stats.json")
            metastats.write_atomic(p, b"good")
            with mock.patch.object(metastats.os, "replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    metastats.write_atomic(p, b"half")
            with open(p, "rb") as f:
                self.assertEqual(f.read(), b"good")
            self.assertEqual(os.listdir(d), ["meta_stats.json"])  # 临时文件也清掉了


class UpdaterTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = os.path.join(self.tmp.name, "data", "meta_stats.json")
        self.stamp = os.path.join(self.tmp.name, "data", "cache", "meta_stats_check.json")
        self.now = 2_000_000_000.0
        self.logs = []
        self.current = metastats.MetaStats(big_data(OLD, 10), origin="bundled")
        self.applied = []

    def updater(self, net):
        def apply(ms):
            self.applied.append(ms)
            self.current = ms

        return metastats.Updater(current=lambda: self.current, apply=apply, log=self.logs.append, urls=URLS,
                                 cache_path=self.cache, stamp_path=self.stamp, opener=net, clock=lambda: self.now)

    def test_newer_remote_is_saved_and_applied(self):
        net = FakeNet(jsDelivr=raw(big_data(NEW, 42)))
        res = self.updater(net).check()
        self.assertEqual(res, {"ok": True, "updated": True, "date": "2026-12-16", "source": "jsDelivr",
                               "message": "已热更新至 2026-12-16"})
        self.assertEqual(self.current.item("npc_dota_hero_x", "item_d")["win_pct"], 42)
        self.assertEqual((self.current.origin, self.current.source), ("cache", "jsDelivr"))
        with open(self.cache, "rb") as f:
            self.assertEqual(f.read(), raw(big_data(NEW, 42)))
        self.assertEqual(self.logs, ["选取率参考已热更新：2026-12-16（600 局全服 / 4 条难5+，来源 jsDelivr）"])
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.cache))), ["cache", "meta_stats.json"])

    def test_same_or_older_remote_not_applied(self):
        for when in (OLD, "2026-12-14T04:00:00+08:00"):
            self.applied.clear()
            res = self.updater(FakeNet(jsDelivr=raw(big_data(when, 99)))).check()
            self.assertEqual((res["ok"], res["updated"], res["message"]), (True, False, "当前已是最新"))
            self.assertEqual(self.applied, [])
            self.assertFalse(os.path.exists(self.cache))
        # 手动强制：版本一样但内容变了才换；更旧的绝不换
        self.assertTrue(self.updater(FakeNet(jsDelivr=raw(big_data(OLD, 77)))).check(force=True)["updated"])
        self.assertEqual(self.current.item("npc_dota_hero_x", "item_d")["win_pct"], 77)
        self.assertFalse(self.updater(FakeNet(jsDelivr=raw(big_data(OLD, 77)))).check(force=True)["updated"])
        self.assertFalse(self.updater(FakeNet(jsDelivr=raw(big_data("2026-12-01", 5)))).check(force=True)["updated"])

    def test_offline_is_harmless(self):
        res = self.updater(FakeNet()).check()
        self.assertEqual((res["ok"], res["updated"], res["date"]), (False, False, "2026-12-15"))
        self.assertIn("继续使用 2026-12-15 的数据", res["message"])
        self.assertEqual(len(self.logs), 1)
        self.assertEqual(self.applied, [])
        self.assertFalse(os.path.exists(self.cache))
        self.assertFalse(os.path.exists(self.stamp))  # 失败不算检查过：下次启动再试

    def test_24h_cooldown(self):
        net = FakeNet(jsDelivr=raw(big_data(OLD)))
        up = self.updater(net)
        self.assertTrue(up.due())  # 缓存不存在，也从没检查过
        self.assertFalse(up.check_if_due()["updated"])  # 远端和当前一样：不写缓存，但记下检查时间
        self.assertTrue(os.path.exists(self.stamp))
        self.now += 23 * 3600
        self.assertFalse(up.due())
        self.assertIsNone(up.check_if_due())
        self.assertEqual(len(net.calls), 1)  # 冷却中没有联网
        self.now += 3600
        self.assertTrue(up.due())
        # 缓存文件的修改时间也算：刚下载过的不再检查
        os.remove(self.stamp)
        metastats.write_atomic(self.cache, raw(big_data(NEW)))
        os.utime(self.cache, (self.now - 60, self.now - 60))
        self.assertFalse(up.due())
        os.utime(self.cache, (self.now - 25 * 3600,) * 2)
        self.assertTrue(up.due())

    def test_cache_write_failure_still_applies_in_memory(self):
        with mock.patch.object(metastats, "write_atomic", side_effect=OSError("read-only")):
            res = self.updater(FakeNet(GitHub=raw(big_data(NEW, 33)))).check()
        self.assertTrue(res["updated"])
        self.assertEqual(res["source"], "GitHub")
        self.assertEqual(self.current.item("npc_dota_hero_x", "item_d")["win_pct"], 33)
        self.assertTrue(any("存不下来" in x for x in self.logs))

    def test_background_thread(self):
        done = threading.Event()
        up = self.updater(FakeNet(jsDelivr=raw(big_data(NEW, 55))))
        up.apply = lambda ms: (self.applied.append(ms), done.set())
        stop = threading.Event()
        t = up.start(stop, first_delay=0)
        self.assertTrue(t.daemon)
        self.assertTrue(done.wait(5))
        stop.set()
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(self.applied[0].item("npc_dota_hero_x", "item_d")["win_pct"], 55)


class HotReloadTest(unittest.TestCase):
    """Catalog / App 热替换以后，建议里马上是新的选取率。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cat = advisor.Catalog(game_rules_data(), TUJIAN, metastats.MetaStats(big_data(OLD, 10), origin="bundled"))
        self.logs = []
        self.app = server.App(self.cat, "T", log=self.logs.append)
        self.app.manual = {"enabled": True, "hero": "hero_x", "gold": 99999, "items": ["item_a"]}

    def pick(self):
        adv = self.app.advice()
        return {p["name"]: p["pick"] for p in adv["pool_antiques"]}["item_d"]["win_pct"], adv["meta_stats_info"]

    def test_app_reload_updates_advice_immediately(self):
        self.assertEqual(self.pick()[0], 10)  # 先算一次，进分析缓存
        up = metastats.Updater(current=lambda: self.app.cat.meta, apply=self.app.reload_meta, log=self.logs.append,
                               urls=URLS, cache_path=os.path.join(self.tmp.name, "meta_stats.json"),
                               stamp_path=os.path.join(self.tmp.name, "stamp.json"),
                               opener=FakeNet(jsDelivr=urllib.error.URLError("blocked"), GitHub=raw(big_data(NEW, 64))))
        self.app.stats_updater = up
        v, rev = self.app.version, self.cat.meta_rev
        res = self.app.update_stats()
        self.assertEqual((res["updated"], res["date"], res["source"]), (True, "2026-12-16", "GitHub"))
        self.assertGreater(self.app.version, v)  # 悬浮窗看 version 变了就刷新
        self.assertEqual(self.cat.meta_rev, rev + 1)
        win, info = self.pick()
        self.assertEqual(win, 64)
        self.assertEqual((info["date"], info["origin"], info["generated_at"]), ("2026-12-16", "cache", NEW))
        self.assertEqual(self.cat.meta.item("npc_dota_hero_x", "item_d")["win_pct"], 64)  # 商店角标 / 悬浮卡片直接查 cat.meta
        self.assertEqual(self.app.update_stats()["message"], "当前已是最新")

    def test_catalog_set_meta_invalidates_cached_analysis(self):
        st = {"hero_name": "npc_dota_hero_x", "gold": 1, "items": [{"name": "item_a", "loc": "inventory"}], "abilities": []}
        def win(adv):
            p = {e["name"]: e["pick"] for e in adv["pool_antiques"]}["item_d"]
            return p and p["win_pct"]

        self.assertEqual(win(advisor.analyze(self.cat, st)), 10)
        self.cat.set_meta(metastats.MetaStats(big_data(NEW, 88)))
        self.assertEqual(win(advisor.analyze(self.cat, st)), 88)
        self.cat.set_meta(None)
        self.assertIsNone(win(advisor.analyze(self.cat, st)))

    def test_without_updater(self):
        res = self.app.update_stats()
        self.assertEqual((res["ok"], res["updated"], res["date"]), (False, False, "2026-12-15"))


class UpdateStatsEndpointTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._log_patch = mock.patch.object(paths, "LOG_DIR", cls._tmp.name)
        cls._log_patch.start()
        cls.app = server.App(advisor.Catalog(game_rules_data(), TUJIAN), "T", log=lambda *a: None)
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
        req = urllib.request.Request(self.base + "/api/update-stats", data=body, method="POST",
                                     headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_local_request_runs_forced_update(self):
        calls = []

        class Stub:
            def check(self, force=False):
                calls.append(force)
                return {"ok": True, "updated": True, "date": "2026-12-16", "source": "jsDelivr", "message": "已热更新至 2026-12-16"}

        self.app.stats_updater = Stub()
        try:
            code, body = self.post()
            self.assertEqual(code, 200)
            self.assertEqual(body, {"ok": True, "updated": True, "date": "2026-12-16", "source": "jsDelivr",
                                    "message": "已热更新至 2026-12-16"})
            self.assertEqual(calls, [True])
            self.assertEqual(self.post(b"")[0], 200)  # 空请求体也行
            self.assertEqual(self.post(ctype="text/plain")[0], 415)  # 别的网站用表单 / 纯文本跨站提交不行
        finally:
            self.app.stats_updater = None
        code, body = self.post()
        self.assertEqual((code, body["ok"], body["updated"]), (200, False, False))

    def test_non_local_request_is_blocked(self):
        calls = []
        self.app.stats_updater = mock.Mock(check=lambda force=False: calls.append(force))
        try:
            with mock.patch.object(self.httpd.RequestHandlerClass, "_is_local", lambda self: False):
                code, body = self.post()
        finally:
            self.app.stats_updater = None
        self.assertEqual((code, body["error"]), (403, "only local"))
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
