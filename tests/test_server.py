"""端到端：启动真实 HTTP 服务，模拟 Dota 2 推送 GSI，检查接口与 SSE 推送。"""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from midway import achievements as ach
from midway import advisor, diagnose, gsi, paths, server
from midway.progress import Progress
from midway.watchlist import Watchlist
from tests.test_advisor import GAMEDATA, TUJIAN, game_rules_data

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "gsi_sample.json")


def post(url, obj):
    req = urllib.request.Request(url, data=json.dumps(obj).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, r.read()


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()  # 测试时的 last_gsi.json 写到临时目录，不污染 logs/
        cls._log_patch = mock.patch.object(paths, "LOG_DIR", cls._tmp.name)
        cls._log_patch.start()
        cat = advisor.Catalog(GAMEDATA, TUJIAN)
        prog = Progress(os.path.join(cls._tmp.name, "progress.json"), {
            "list": [{"id": ach.ANTIQUE_ONE, "cn": "打造一件古董"},
                     {"id": ach.ANTIQUE_ALL, "cn": "打造2件不同的古董", "target": 2}],
            "antiques": ["item_d", "item_apex"],
        }, GAMEDATA["items"], log=lambda *a: None)
        cls.app = server.App(cat, "TEST_TOKEN", meta={"client_version": "test"}, log=lambda *a: None, progress=prog)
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

    def payload(self, **items):
        with open(FIXTURE, encoding="utf-8") as f:
            p = json.load(f)
        p["hero"]["name"] = "npc_dota_hero_x"
        p["items"] = {k: {"name": v} for k, v in items.items()}
        return p

    def test_01_no_data_note(self):
        _, body = get(self.base + "/api/advice")
        adv = json.loads(body)
        self.assertEqual(adv["status"]["mode"], "gsi")
        self.assertTrue(any("还没收到游戏数据" in n for n in adv["status"]["notes"]))

    def test_02_bad_token_rejected(self):
        p = self.payload(slot0="item_a")
        p["auth"]["token"] = "wrong"
        with self.assertRaises(urllib.error.HTTPError) as cm:
            post(self.base + "/gsi", p)
        self.assertEqual(cm.exception.code, 403)

    def test_03_gsi_to_advice(self):
        status, body = post(self.base + "/gsi", self.payload(slot0="item_a", slot1="item_b", stash0="item_e"))
        self.assertEqual((status, body), (200, {"ok": True}))
        _, raw = get(self.base + "/api/advice")
        adv = json.loads(raw)
        self.assertTrue(adv["status"]["connected"])
        self.assertEqual(adv["hero"]["cn"], "测试英雄")
        self.assertEqual(adv["gold"], 2350)
        craft = {e["name"]: e for e in adv["craftable"]}
        self.assertIn("item_d", craft)
        self.assertTrue(craft["item_d"]["in_pool"])

    def test_04_manual_mode(self):
        status, body = post(self.base + "/api/manual",
                            {"enabled": True, "hero": "hero_x", "gold": 0, "items": ["item_bracer", "item_bracer", "bogus"]})
        self.assertEqual(body["unknown"], ["bogus"])
        adv = json.loads(get(self.base + "/api/advice")[1])
        self.assertEqual(adv["status"]["mode"], "manual")
        self.assertIn("item_vambrace", [e["name"] for e in adv["craftable"]])
        post(self.base + "/api/manual", {"enabled": False})
        adv = json.loads(get(self.base + "/api/advice")[1])
        self.assertEqual(adv["status"]["mode"], "gsi")

    def test_05_sse_first_event(self):
        with urllib.request.urlopen(self.base + "/api/events", timeout=5) as r:
            self.assertIn("text/event-stream", r.headers["Content-Type"])
            lines = []
            while True:
                line = r.readline().decode("utf-8").rstrip("\n")
                if not line:
                    break
                lines.append(line)
        self.assertEqual(lines[0], "event: advice")
        adv = json.loads(lines[1][len("data: "):])
        self.assertIn("craftable", adv)

    def test_06_static_and_traversal(self):
        status, body = get(self.base + "/")
        self.assertEqual(status, 200)
        html = body.decode("utf-8")
        self.assertIn("迷乱奇境助手", html)
        # 「实用小技巧」卡片已在 v1.6.0 移除，详情页不能再有它
        self.assertNotIn("sec-tips", html)
        self.assertNotIn("实用小技巧", html)
        self.assertEqual(get(self.base + "/static/app.js")[0], 200)
        # 本英雄商店池：Dota 2 商店风格图标墙，整格就是关注按钮（data-watch），悬停走 #tip（data-item）
        self.assertIn('id="sec-pool"', html)
        js = get(self.base + "/static/app.js")[1].decode("utf-8")
        self.assertIn("点击图标即可加入 / 取消收藏，按通关局选取率排序", js)
        self.assertRegex(js, r'class="\$\{cls\}" data-watch="\$\{esc\(p\.name\)\}" data-on=.*data-item=')
        for name in ("专属古董", "常规成品", "shop-tile", "tile-star", "tile-pct", "tile-own", "tile-name"):
            self.assertIn(name, js)
        css = get(self.base + "/static/style.css")[1].decode("utf-8")
        self.assertIn("grid-template-columns: repeat(auto-fill", css)
        self.assertIn("text-overflow: ellipsis", css)
        for bad in ("/static/../run.py", "/static/..%2frun.py", "/static/"):
            with self.assertRaises(urllib.error.HTTPError) as cm:
                get(self.base + bad)
            self.assertIn(cm.exception.code, (400, 404))

    def test_09_version_and_diagnostic_logs(self):
        v0 = self.app.version
        post(self.base + "/gsi", self.payload(slot0="item_a"))
        self.assertGreater(self.app.version, v0)
        v1 = self.app.version
        post(self.base + "/api/manual", {"enabled": False})
        self.assertGreater(self.app.version, v1)
        log_dir = paths.LOG_DIR
        with open(os.path.join(log_dir, "gsi_events.log"), encoding="utf-8") as f:
            events = f.read()
        self.assertIn("英雄=npc_dota_hero_x", events)
        self.assertIn("自定义模式=dark_carnival", events)
        with open(os.path.join(log_dir, "last_gsi_ingame.json"), encoding="utf-8") as f:
            saved = json.load(f)
        self.assertNotIn("auth", saved)  # 令牌不写进日志
        self.assertEqual(saved["hero"]["name"], "npc_dota_hero_x")

    def test_10_fullscreen_note(self):
        self.app.display_mode = "fullscreen"
        try:
            adv = json.loads(get(self.base + "/api/advice")[1])
            self.assertTrue(any("无边框窗口" in n for n in adv["status"]["notes"]))
        finally:
            self.app.display_mode = None

    def test_11_progress_endpoint_and_flags(self):
        post(self.base + "/gsi", self.payload(slot0="item_a", slot1="item_b", stash0="item_e"))
        adv = json.loads(get(self.base + "/api/advice")[1])
        self.assertEqual(adv["progress"]["account"], "1")
        d = next(e for e in adv["craftable"] if e["name"] == "item_d")
        self.assertTrue(d["ach_new"])
        self.assertFalse(next(e for e in adv["craftable"] if e["name"] == "item_c")["ach_new"])
        _, body = post(self.base + "/api/progress", {"type": "antique", "id": "item_d", "value": True})
        self.assertTrue(body["ok"])
        adv = json.loads(get(self.base + "/api/advice")[1])
        self.assertFalse(next(e for e in adv["craftable"] if e["name"] == "item_d")["ach_new"])
        self.assertEqual(adv["progress"]["antiques"]["count"], 1)
        self.assertTrue(next(r for r in adv["progress"]["achievements"] if r["id"] == ach.ANTIQUE_ONE)["done"])
        self.assertFalse(post(self.base + "/api/progress", {"type": "achievement", "id": "nope", "value": True})[1]["ok"])

    def test_12_api_requires_json_and_local_host(self):
        req = urllib.request.Request(self.base + "/api/progress", method="POST",
                                     data=b'{"type":"antique","id":"item_apex","value":true}',
                                     headers={"Content-Type": "text/plain"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 415)
        req = urllib.request.Request(self.base + "/api/advice", headers={"Host": "evil.example.com"})
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 403)
        self.assertNotIn("auth", json.loads(get(self.base + "/api/raw")[1]))

    def test_13_icons_endpoint(self):
        class StubIcons:
            def png(self, name, height=0):
                return b"\x89PNG-fake" if name == "item_a" else None

        self.app.icons = StubIcons()
        try:
            with urllib.request.urlopen(self.base + "/icons/item_a.png", timeout=5) as r:
                self.assertEqual(r.headers["Content-Type"], "image/png")
                self.assertIn("max-age", r.headers["Cache-Control"])
                self.assertEqual(r.read(), b"\x89PNG-fake")
            with self.assertRaises(urllib.error.HTTPError) as cm:
                get(self.base + "/icons/item_b.png")
            self.assertEqual(cm.exception.code, 404)
        finally:
            self.app.icons = None

    def test_08_second_instance_cannot_bind_same_port(self):
        with self.assertRaises(OSError):
            server.serve(self.app, "127.0.0.1", self.httpd.server_address[1])

    def test_07_catalog(self):
        cat = json.loads(get(self.base + "/api/catalog")[1])
        self.assertEqual(cat["heroes"][0]["id"], "hero_x")
        self.assertIn("item_apex", [i["name"] for i in cat["items"]])
        # 详情页搜索和悬浮面板用同一份别名表、同一个「其他装备」上限
        self.assertEqual(cat["search"]["aliases"]["item_greater_crit"], ["大炮"])
        self.assertEqual(cat["search"]["other_limit"], 14)


class DiagnosisAppTest(unittest.TestCase):
    """收不到游戏数据时的诊断接进 App 以后：提示内容、自动补写配置、令牌对不上。不起 HTTP 服务。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.logs = []
        self.app = server.App(advisor.Catalog(GAMEDATA, TUJIAN), "T", log=self.logs.append)

    def tearDown(self):
        self.tmp.cleanup()

    def notes(self):
        return self.app.advice()["status"]["notes"]

    def test_disabled_by_default(self):
        self.assertIsNone(self.app.run_diagnosis(force=True))  # 测试里不会去读真实的游戏进程

    def test_fallback_hint_for_typo(self):
        chk = gsi.check_flag("-gamestateintergration")
        self.app.launch = [{"account": "1", "options": "-gamestateintergration", "has_flag": False, "flag": chk}]
        notes = self.notes()
        self.assertTrue(notes[0].startswith("还没收到游戏数据"))
        self.assertTrue(any("「-gamestateintergration」，拼写不对" in n for n in notes), notes)

    def test_bad_token_note(self):
        self.app.note_bad_token()
        self.assertIn("令牌对不上", self.notes()[0])
        self.assertTrue(any("令牌对不上" in m for m in self.logs))

    def test_game_in_other_folder_gets_cfg_and_restart_note(self):
        real = os.path.join(self.tmp.name, "lib2", "dota 2 beta")
        os.makedirs(os.path.join(real, "game", "dota"))
        exe = os.path.join(real, "game", "bin", "win64", "dota2.exe")
        proc = diagnose.Proc(pid=10, ppid=5, name="dota2.exe", exe=exe,
                             cmdline=f'"{exe}" -perfectworld -gamestateintegration', started=time.time() - 600)
        ok = gsi.check_flag("-gamestateintegration")
        app = self.app
        app.diag_enabled, app.auto_fix_cfg = True, True
        app.dota_dir, app.gsi_port = os.path.join(self.tmp.name, "lib1", "dota 2 beta"), 3010
        with mock.patch.object(diagnose, "processes", return_value=[proc]), \
                mock.patch.object(diagnose, "steam_configs", return_value=[]), \
                mock.patch.object(gsi, "launch_options",
                                  return_value=[{"account": "1", "options": "", "has_flag": True, "flag": ok}]):
            res = app.run_diagnosis(force=True)
        self.assertEqual(res["state"], "restart")
        cfg_path = os.path.join(real, "game", "dota", "cfg", "gamestate_integration", gsi.CFG_NAME)
        with open(cfg_path, encoding="utf-8") as f:
            self.assertEqual(f.read(), gsi.cfg_text(3010, "T"))
        notes = self.notes()
        self.assertIn("重启一次 Dota 2", notes[0])
        self.assertIn(real, notes[-1])
        self.assertTrue(any("已把 GSI 配置写到" in m for m in self.logs))
        # 收到数据以后不再诊断
        with open(FIXTURE, encoding="utf-8") as f:
            payload = json.load(f)
        with mock.patch.object(paths, "LOG_DIR", self.tmp.name):
            app.on_gsi(payload)
        self.assertIsNone(app.run_diagnosis(force=True))
        self.assertFalse(any(n.startswith("还没收到游戏数据") for n in self.notes()))


class WatchSettingsServerTest(unittest.TestCase):
    """关注列表、悬浮窗设置接口，以及按游戏规则（古董要等商店刷出）给出的建议。"""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls._log_patch = mock.patch.object(paths, "LOG_DIR", cls._tmp.name)
        cls._log_patch.start()
        data = game_rules_data()
        data["items"]["item_relic_a"]["stats"] = {"lines": [], "abilities": [{"title": "", "text": "说明"}], "notes": []}
        prog = Progress(os.path.join(cls._tmp.name, "progress.json"),
                        {"list": [{"id": ach.ANTIQUE_ONE, "cn": "打造一件古董"}], "antiques": ["item_d"]},
                        data["items"], log=lambda *a: None)
        cls.saved = []
        cls.cfg = {"token": "T", "floater": {"x": 1}}
        cls.app = server.App(advisor.Catalog(data, TUJIAN), "T", log=lambda *a: None, progress=prog,
                             watchlist=Watchlist(os.path.join(cls._tmp.name, "watch.json")),
                             cfg=cls.cfg, save_cfg=lambda c: cls.saved.append(json.loads(json.dumps(c))))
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

    def advice(self):
        return json.loads(get(self.base + "/api/advice")[1])

    def test_watch_endpoint(self):
        post(self.base + "/api/manual", {"enabled": True, "hero": "hero_x", "items": ["item_a"]})
        try:
            _, body = post(self.base + "/api/watch", {"hero": "hero_x", "item": "item_vambrace", "value": True})
            self.assertEqual(body, {"ok": True, "watch": ["item_vambrace"]})
            adv = self.advice()
            self.assertEqual([e["name"] for e in adv["watch"]], ["item_vambrace"])
            self.assertEqual(adv["shopping"][0]["name"], "item_bracer")
            self.assertFalse(post(self.base + "/api/watch", {"hero": "hero_x", "item": "item_nope", "value": True})[1]["ok"])
            self.assertFalse(post(self.base + "/api/watch", {"item": "item_d", "value": True})[1]["ok"])
            # 悬浮面板右键：切换当前英雄的关注
            self.assertFalse(self.app.toggle_watch("item_vambrace"))
            self.assertTrue(self.app.toggle_watch("item_d"))
            self.assertEqual([e["name"] for e in self.advice()["watch"]], ["item_d"])
            self.app.toggle_watch("item_d")
        finally:
            post(self.base + "/api/manual", {"enabled": False})

    def test_watch_batch_endpoint(self):
        post(self.base + "/api/manual", {"enabled": True, "hero": "hero_x", "items": ["item_a"]})
        try:
            post(self.base + "/api/watch", {"hero": "hero_x", "item": "item_d", "value": True})
            # 追加：只加还没收藏的，不认识的物品跳过；返回最新的建议（关注区、商店池已经跟着变）
            _, body = post(self.base + "/api/watch-batch",
                           {"hero": "hero_x", "items": ["item_vambrace", "item_d", "item_nope", "item_apex"]})
            self.assertTrue(body["ok"])
            self.assertEqual(body["watch"], ["item_vambrace", "item_apex", "item_d"])
            self.assertEqual(body["added"], ["item_vambrace", "item_apex"])
            self.assertEqual([e["name"] for e in body["state"]["watch"]], body["watch"])
            self.assertTrue(next(p for p in body["state"]["pool_antiques"] if p["name"] == "item_apex")["watched"])
            # 替换：当前英雄的收藏换成这套；不给 hero 时用当前英雄
            _, body = post(self.base + "/api/watch-batch", {"items": ["item_c", "item_d"], "replace": True})
            self.assertEqual(body["watch"], ["item_c", "item_d"])
            self.assertEqual([e["name"] for e in self.advice()["watch"]], ["item_c", "item_d"])
            for bad in ({"hero": "hero_x", "items": ["item_nope"]}, {"hero": "hero_x", "items": "item_d"},
                        {"hero": "nobody", "items": ["item_d"]}):
                self.assertFalse(post(self.base + "/api/watch-batch", bad)[1]["ok"], bad)
            self.assertEqual(self.app.watchlist.get("hero_x"), ["item_c", "item_d"])  # 失败的请求不改收藏
            # 非本机：403，收藏不变
            handler = self.httpd.RequestHandlerClass
            with mock.patch.object(handler, "_is_local", lambda self: False):
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    post(self.base + "/api/watch-batch", {"hero": "hero_x", "items": ["item_apex"], "replace": True})
            self.assertEqual(cm.exception.code, 403)
            self.assertEqual(self.app.watchlist.get("hero_x"), ["item_c", "item_d"])
            # 不是 JSON 请求头：415
            req = urllib.request.Request(self.base + "/api/watch-batch", method="POST", data=b'{"items":["item_d"]}',
                                         headers={"Content-Type": "text/plain"})
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(cm.exception.code, 415)
            # App 直接调用（悬浮面板「全收藏」）：通知商店读屏
            seen = []
            self.app.shop_watch = mock.Mock(update=lambda adv: seen.append([e["name"] for e in adv["watch"]]))
            try:
                res = self.app.apply_watch_batch(None, ["item_apex"])
            finally:
                self.app.shop_watch = None
            self.assertTrue(res["ok"])
            self.assertEqual(seen, [["item_apex", "item_c", "item_d"]])
        finally:
            self.app.watchlist.set_many("hero_x", [], replace=True)
            post(self.base + "/api/manual", {"enabled": False})

    def test_settings_endpoint(self):
        _, body = post(self.base + "/api/settings", {"only_with_dota": True})
        # 商店画框、纪念品选取率角标、商店装备选取率角标、神秘洗牌自动追踪默认打开；
        # 测试里没有读屏线程，所以可用标志为 False（详情页不显示这几个开关）
        self.assertEqual(body["settings"], {"only_with_dota": True, "click_through": False,
                                            "shop_marks": True, "souvenir_hints": True, "shop_pick_hints": True,
                                            "shuffle_auto": True,
                                            "float_scale": 1.0, "float_opacity": 1.0,
                                            "shop_marks_available": False, "shuffle_available": False})
        self.assertEqual(self.cfg["floater"], {"x": 1, "only_with_dota": True})  # 其他字段保留
        self.assertTrue(self.saved[-1]["floater"]["only_with_dota"])
        self.assertTrue(self.advice()["settings"]["only_with_dota"])
        self.assertFalse(post(self.base + "/api/settings", {"other": 1})[1]["ok"])
        _, body = post(self.base + "/api/settings", {"shop_marks": False})
        self.assertFalse(body["settings"]["shop_marks"])
        self.assertFalse(self.cfg["floater"]["shop_marks"])
        _, body = post(self.base + "/api/settings", {"souvenir_hints": False})
        self.assertFalse(body["settings"]["souvenir_hints"])
        self.assertTrue(body["settings"]["only_with_dota"])
        self.assertFalse(self.cfg["floater"]["souvenir_hints"])
        self.assertFalse(self.advice()["settings"]["souvenir_hints"])
        # 商店装备选取率角标：单独的开关，和画框、纪念品角标互不影响
        _, body = post(self.base + "/api/settings", {"shop_pick_hints": False})
        self.assertFalse(body["settings"]["shop_pick_hints"])
        self.assertFalse(body["settings"]["souvenir_hints"])
        self.assertFalse(body["settings"]["shop_marks"])
        self.assertFalse(self.cfg["floater"]["shop_pick_hints"])
        _, body = post(self.base + "/api/settings", {"shop_marks": True})
        self.assertTrue(body["settings"]["shop_marks"])
        self.assertFalse(body["settings"]["shop_pick_hints"])
        # 神秘洗牌自动追踪：独立开关，互不影响
        _, body = post(self.base + "/api/settings", {"shuffle_auto": False})
        self.assertFalse(body["settings"]["shuffle_auto"])
        self.assertFalse(self.cfg["floater"]["shuffle_auto"])
        post(self.base + "/api/settings", {"only_with_dota": False, "shop_marks": True, "souvenir_hints": True,
                                           "shop_pick_hints": True, "shuffle_auto": True})

    def test_float_scale_setting(self):
        self.assertEqual(self.advice()["settings"]["float_scale"], 1.0)
        _, body = post(self.base + "/api/settings", {"float_scale": 1.25})
        self.assertTrue(body["ok"])
        self.assertEqual(body["settings"]["float_scale"], 1.25)
        self.assertEqual(self.cfg["floater"]["float_scale"], 1.25)
        self.assertEqual(self.saved[-1]["floater"]["float_scale"], 1.25)  # 持久化到 config.json
        self.assertEqual(self.cfg["floater"]["x"], 1)  # 其他字段保留
        self.assertEqual(self.advice()["settings"]["float_scale"], 1.25)
        # 超出 80%~150% 的按边界保存
        self.assertEqual(post(self.base + "/api/settings", {"float_scale": 3})[1]["settings"]["float_scale"], 1.5)
        self.assertEqual(self.cfg["floater"]["float_scale"], 1.5)
        self.assertEqual(post(self.base + "/api/settings", {"float_scale": 0.2})[1]["settings"]["float_scale"], 0.8)
        # 不是数字：拒绝，原值不变
        for bad in ("big", True, None, [1]):
            _, body = post(self.base + "/api/settings", {"float_scale": bad})
            self.assertFalse(body["ok"], bad)
            self.assertEqual(self.cfg["floater"]["float_scale"], 0.8)
        # 和开关一起改；手改 config.json 写坏了时按默认值显示
        _, body = post(self.base + "/api/settings", {"float_scale": 1, "click_through": False})
        self.assertEqual(body["settings"]["float_scale"], 1.0)
        self.cfg["floater"]["float_scale"] = "oops"
        self.assertEqual(self.advice()["settings"]["float_scale"], 1.0)
        self.cfg["floater"] = {"x": 1}  # 还原，别影响同一个类里的其他测试

    def test_float_opacity_setting(self):
        self.assertEqual(self.advice()["settings"]["float_opacity"], 1.0)  # 默认完全不透明
        _, body = post(self.base + "/api/settings", {"float_opacity": 0.7})
        self.assertTrue(body["ok"])
        self.assertEqual(body["settings"]["float_opacity"], 0.7)
        self.assertEqual(self.cfg["floater"]["float_opacity"], 0.7)
        self.assertEqual(self.saved[-1]["floater"]["float_opacity"], 0.7)  # 持久化到 config.json
        self.assertEqual(self.cfg["floater"]["x"], 1)
        self.assertEqual(self.advice()["settings"]["float_opacity"], 0.7)
        # 超出 40%~100% 的按边界保存
        self.assertEqual(post(self.base + "/api/settings", {"float_opacity": 0.1})[1]["settings"]["float_opacity"], 0.4)
        self.assertEqual(post(self.base + "/api/settings", {"float_opacity": 5})[1]["settings"]["float_opacity"], 1.0)
        self.assertEqual(post(self.base + "/api/settings", {"float_opacity": 0.555})[1]["settings"]["float_opacity"],
                         0.56)
        # 不是数字（字符串、布尔、NaN、空）：拒绝，原值不变
        for bad in ("half", True, False, float("nan"), None, [0.5], {"v": 0.5}):
            _, body = post(self.base + "/api/settings", {"float_opacity": bad})
            self.assertFalse(body["ok"], bad)
            self.assertIn("不透明度", body["error"])
            self.assertEqual(self.cfg["floater"]["float_opacity"], 0.56)
        # 和大小一起改：互不影响；一个不合法时整次都不保存
        _, body = post(self.base + "/api/settings", {"float_opacity": 0.8, "float_scale": 1.2})
        self.assertEqual((body["settings"]["float_opacity"], body["settings"]["float_scale"]), (0.8, 1.2))
        self.assertFalse(post(self.base + "/api/settings", {"float_opacity": 0.5, "float_scale": "x"})[1]["ok"])
        self.assertEqual(self.cfg["floater"]["float_opacity"], 0.8)
        self.cfg["floater"]["float_opacity"] = "oops"  # 手改 config.json 写坏了：按默认值
        self.assertEqual(self.advice()["settings"]["float_opacity"], 1.0)
        self.cfg["floater"] = {"x": 1}

    def test_ready_antique_and_achievement_flag(self):
        with open(FIXTURE, encoding="utf-8") as f:
            p = json.load(f)
        p["auth"]["token"] = "T"
        p["hero"]["name"] = "npc_dota_hero_x"
        p["items"] = {"slot0": {"name": "item_c"}, "slot1": {"name": "item_e"}}
        post(self.base + "/gsi", p)
        adv = self.advice()
        d = next(e for e in adv["ready"] if e["name"] == "item_d")
        self.assertTrue(d["ach_new"])
        self.assertNotIn("item_d", [e["name"] for e in adv["craftable"]])
        self.assertEqual(adv["pool_source"], "game")

    def test_catalog_has_souvenirs_and_shop(self):
        cat = json.loads(get(self.base + "/api/catalog")[1])
        relic = next(i for i in cat["items"] if i["name"] == "item_relic_a")
        self.assertEqual(relic["kind"], "souvenir")
        self.assertNotIn("item_relic_b", [i["name"] for i in cat["items"]])  # 没有说明的不列
        self.assertTrue(next(i for i in cat["items"] if i["name"] == "item_d")["shop_only"])
        self.assertEqual(cat["shop"]["limited"]["discount_pct"], 20)
        self.assertIn("hero_y", [h["id"] for h in cat["heroes"]])


if __name__ == "__main__":
    unittest.main()
