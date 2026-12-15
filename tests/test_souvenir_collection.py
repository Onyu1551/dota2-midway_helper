"""「收集所有纪念品」：定义文件规则、计入清单、成就记录推导与兼容、「新」感叹号读屏、角标文案、接口。"""
import json
import os
import tempfile
import threading
import unittest
import urllib.request
from types import SimpleNamespace

from midway import achievements as ach
from midway import advisor, paths, server, shopscan
from midway.progress import Progress
from tests.test_advisor import GAMEDATA, TUJIAN

ITEMS = {
    "item_s1": {"cn": "甲纪念品", "kind": "souvenir"},
    "item_s2": {"cn": "乙纪念品", "kind": "souvenir"},
    "item_s3": {"cn": "丙纪念品", "kind": "souvenir"},
    "item_off": {"cn": "停用纪念品", "kind": "souvenir", "disabled": True},
    "item_a": {"cn": "古董", "kind": "antique", "custom": True},
}
POOLS = {"h1": {"npc": "npc_dota_hero_a", "souvenirs": ["item_s1", "item_s2"], "flex_souvenirs": ["item_s2"]},
         "h2": {"npc": "npc_dota_hero_b", "souvenirs": ["item_s3"], "flex_souvenirs": ["item_off", "item_s1"]}}
DEFS = {
    "list": [{"id": ach.SOUVENIR_ALL, "cn": "收集所有纪念品", "note": "（需击败第一个首领才会计入）"},
             {"id": "play_the_mode", "cn": "游玩"},
             {"id": ach.ALL, "cn": "完成所有成就"}],
    "antiques": [],
    "souvenirs": ["item_s1", "item_s2", "item_s3"],
    "souvenir_source": "pools",
}


class RuleAndListTest(unittest.TestCase):
    def test_requirements_from_parsed_vdata(self):
        root = {"generic_data_type": "CDOTADarkCarnivalAchievementDefinition",
                "win_with_all_souvenirs": {"m_vecRequirements": [
                    {"m_eType": ach.SOUVENIR_COLLECTION, "m_bRequireWholeCollection": True}]},
                "bad": {"m_vecRequirements": "x"}}
        reqs = ach.requirements(root)
        self.assertEqual(reqs[ach.SOUVENIR_ALL][0]["m_eType"], ach.SOUVENIR_COLLECTION)
        self.assertNotIn("bad", reqs)
        self.assertEqual(ach.requirements(None), {})

    def test_souvenir_list_sources(self):
        names, src = ach.souvenir_list(ITEMS, POOLS)
        self.assertEqual((names, src), (["item_s1", "item_s2", "item_s3"], "pools"))  # 并集、去重、去掉停用的
        names, src = ach.souvenir_list(ITEMS, POOLS, [{"m_vecItemNames": ["item_s3", "item_x", "item_s3"]}])
        self.assertEqual((names, src), (["item_s3"], "vdata"))  # 定义文件逐条列出时以它为准
        names, src = ach.souvenir_list(ITEMS, None)
        self.assertEqual((names, src), (["item_s1", "item_s2", "item_s3"], "items"))

    def test_build_without_parsable_vdata_uses_pools(self):
        from tests.test_kv3_achievements import FakeVPK, make_kv3_v5, make_resource
        strs = ["generic_data_type", "win_with_all_souvenirs", "#DOTA_DarkCarnivalAchievement_win_with_all_souvenirs"]
        vpk = FakeVPK({ach.VDATA: make_resource(make_kv3_v5(strs))})
        d = ach.build(vpk, {"dota_darkcarnivalachievement_win_with_all_souvenirs": "收集所有纪念品<br>（需击败第一个首领才会计入）"},
                      {}, ITEMS, log=lambda m: None, pools=POOLS)
        self.assertEqual([a["id"] for a in d["list"]], [ach.SOUVENIR_ALL])
        self.assertEqual(d["list"][0]["note"], "（需击败第一个首领才会计入）")
        self.assertEqual(d["souvenirs"], ["item_s1", "item_s2", "item_s3"])
        self.assertEqual(d["souvenir_source"], "pools")


@unittest.skipUnless(paths.dota_dir() and os.path.isfile(paths.GAMEDATA_JSON), "需要本机 Dota 2 和提取好的游戏数据")
class RealSouvenirListTest(unittest.TestCase):
    def test_real_vdata_rule_and_list(self):
        from midway.vpk import VPK
        with open(paths.GAMEDATA_JSON, encoding="utf-8") as f:
            gd = json.load(f)
        vpk = VPK(paths.game_paths(paths.dota_dir())["main_vpk"])
        d = ach.build(vpk, {}, {}, gd["items"], log=lambda m: None, pools=gd["pools"])
        self.assertEqual(d["souvenir_rule"], {"type": ach.SOUVENIR_COLLECTION, "whole": True})
        self.assertEqual(d["souvenir_source"], "pools")
        self.assertGreater(len(d["souvenirs"]), 150)
        self.assertTrue(all(gd["items"][n]["kind"] == "souvenir" and not gd["items"][n].get("disabled")
                            for n in d["souvenirs"]))


class ProgressSouvenirTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "progress.json")
        self.logs = []

    def make(self, defs=DEFS, pools=None):
        return Progress(self.path, defs, ITEMS, log=self.logs.append, pools=pools)

    def row(self, s, aid):
        return next(r for r in s["achievements"] if r["id"] == aid)

    def test_auto_badge_manual_and_derivation(self):
        p = self.make()
        self.assertEqual(p.note_souvenirs(["item_s1", "item_a", "item_off", "item_s1"]), ["item_s1"])
        self.assertTrue(p.set_souvenir("item_s2", True))
        self.assertEqual(p.note_souvenirs(["item_s2"]), [])  # 手动勾过的不改来源
        self.assertFalse(p.set_souvenir("item_a", True))
        s = p.summary()["souvenirs"]
        self.assertEqual((s["count"], s["total"], s["list_known"], s["complete"]), (2, 3, True, False))
        by = {it["name"]: it for it in s["items"]}
        self.assertEqual((by["item_s1"]["how"], by["item_s2"]["how"], by["item_s3"]["how"]), ("auto_badge", "manual", None))
        self.assertTrue(by["item_s1"]["at"])
        self.assertEqual(p.pending_souvenirs(), {"item_s3"})
        p.note_souvenirs(["item_s3"])
        s = p.summary()
        self.assertTrue(s["souvenirs"]["complete"])
        self.assertTrue(self.row(s, ach.SOUVENIR_ALL)["auto"])
        self.assertFalse(self.row(s, ach.ALL)["done"])  # 还差「游玩」
        p.set_done("play_the_mode", True)
        self.assertTrue(self.row(p.summary(), ach.ALL)["auto"])  # 参与「完成所有成就」推导
        self.assertEqual(p.pending_souvenirs(), set())
        p.set_souvenir("item_s1", False)  # 手动取消（只有手动能取消）
        self.assertFalse(self.row(p.summary(), ach.SOUVENIR_ALL)["done"])

    def test_old_files_still_load(self):
        with open(self.path, "w", encoding="utf-8") as f:  # v1.5 的记录：没有 souvenirs
            json.dump({"version": 1, "current": "9", "profiles": {"9": {"antiques": {}, "done": {"play_the_mode": True}}}}, f)
        p = self.make()
        s = p.summary()
        self.assertEqual(s["account"], "9")
        self.assertEqual(s["souvenirs"]["count"], 0)
        self.assertTrue(self.row(s, "play_the_mode")["done"])
        p.note_souvenirs(["item_s1"])
        with open(self.path, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["profiles"]["9"]["souvenirs"]["item_s1"]["how"], "auto_badge")
        self.assertTrue(data["profiles"]["9"]["done"]["play_the_mode"])

    def test_old_gamedata_without_list(self):
        old = {"list": DEFS["list"], "antiques": []}  # 旧版 gamedata.json：achievements 里没有 souvenirs
        s = self.make(old, POOLS).summary()["souvenirs"]
        self.assertEqual((s["total"], s["source"], s["list_known"]), (3, "pools", True))
        s = self.make(old, None).summary()["souvenirs"]
        self.assertEqual((s["total"], s["source"], s["list_known"]), (3, "items", False))


# ---------------------------------------------------------------- 「新」感叹号读屏
BG = (24, 22, 26)          # 选项按钮底色
PLATE = (52, 48, 44)       # 金属圆盘
ART = (226, 182, 84)       # 纪念品图案：故意用金色，不能被当成「新」标记
CREAM = (247, 219, 179)    # .NewSouvenirBadge 渐变上端
YELLOW = (0xff, 0xd8, 0x4a)  # 商店里的 wash-color


def scene(box, where="dialog", badge=None, W=400, H=300, cover=None):
    """画一张 rgb 图：box（窗口坐标）里是纪念品，badge 是徽标颜色（None = 没有），cover = 盖一块亮色矩形。"""
    side, b, m = shopscan.NEW_BADGE[where]
    x0, y0, w, _ = box
    k = w / side
    cx, cy = x0 + w / 2, y0 + w / 2
    art_r = (shopscan.NEW_ART_R[where] - (3 if where == "dialog" else 2)) * k
    px = bytearray(W * H * 3)
    for y in range(H):
        for x in range(W):
            c = BG
            d2 = (x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2
            if x0 <= x < x0 + w and y0 <= y < y0 + w:
                c = PLATE
                if d2 <= art_r ** 2:
                    c = ART
                elif d2 <= (shopscan.NEW_ART_R[where] * k) ** 2:
                    c = (0, 0, 0)
            if badge is not None:
                u = (x + 0.5 - (x0 + (side - m - b) * k)) / (b * k) * 24
                v = (y + 0.5 - (y0 + m * k)) / (b * k) * 24
                if 0 <= u < 24 and 0 <= v < 24 and shopscan._alert_shape(u, v):
                    c = badge
            if cover and cover[0] <= x < cover[0] + cover[2] and cover[1] <= y < cover[1] + cover[3]:
                c = (235, 235, 240)
            o = (y * W + x) * 3
            px[o:o + 3] = bytes(c)
    return shopscan.Image(W, H, bytes(px), "rgb")


class NewBadgeTest(unittest.TestCase):
    def test_alert_shape(self):
        self.assertTrue(shopscan._alert_shape(4, 6))        # 气泡左边实心
        self.assertFalse(shopscan._alert_shape(12, 7))      # 「!」竖条镂空
        self.assertFalse(shopscan._alert_shape(12, 14.8))   # 「!」圆点镂空
        self.assertIsNone(shopscan._alert_shape(20, 23))    # 气泡外（尾巴在左边）
        self.assertTrue(shopscan._alert_shape(6, 21))       # 尾巴
        self.assertIsNone(shopscan._alert_shape(0.5, 1))

    def test_dialog_badge_on_off_at_resolutions(self):
        for s in (720 / 1080, 1.0, 1440 / 1080, 2.0):  # 720p 窗口化、1080p、1440p、4K
            side = round(80 * s)
            box = (37, 41, side, side)
            for color in (CREAM, (171, 159, 128), (255, 255, 255)):  # 渐变上下端、脉冲最亮时接近白
                img = scene(box, badge=color, W=side + 80, H=side + 80)
                self.assertIs(shopscan.new_badge(img, box), True, (s, color))
            img = scene(box, badge=None, W=side + 80, H=side + 80)
            self.assertIs(shopscan.new_badge(img, box), False, s)  # 金色图案不会被当成标记

    def test_shop_badge(self):
        box = (20, 30, 56, 56)
        self.assertIs(shopscan.new_badge(scene(box, "shop", YELLOW, 120, 120), box, "shop"), True)
        self.assertIs(shopscan.new_badge(scene(box, "shop", None, 120, 120), box, "shop"), False)

    def test_uncertain_cases(self):
        box = (37, 41, 80, 80)
        x, y, w, h = shopscan.new_badge_region(box)
        half = scene(box, badge=None, cover=(x, y, w // 2 + 3, h), W=200, H=200)
        self.assertIsNone(shopscan.new_badge(half, box))  # 一半被亮色说明框挡住：不确定
        full = scene(box, badge=None, cover=(x, y, w, h), W=200, H=200)
        self.assertIsNone(shopscan.new_badge(full, box))  # 整块亮：「!」处不暗，不算标记
        crop = scene(box, badge=CREAM, W=200, H=200).crop(0, 0, 100, 200)
        self.assertIsNone(shopscan.new_badge(crop, box))  # 取样点不在截图里
        dim = tuple(int(c * 0.35 + p * 0.65) for c, p in zip(CREAM, PLATE))
        self.assertIn(shopscan.new_badge(scene(box, badge=dim, W=200, H=200), box), (None, False))  # 渐显中：绝不说「有」

    def test_region_covers_points(self):
        box = (100, 50, 160, 160)
        x, y, w, h = shopscan.new_badge_region(box)
        solid, hole = shopscan.new_badge_points(box)
        for px, py in solid + hole:
            self.assertTrue(x <= px < x + w and y <= py < y + h)
        self.assertLessEqual(x + w, box[0] + box[2] + 3)  # 只截右上角一小块


class HintTextTest(unittest.TestCase):
    def test_texts_and_styles(self):
        h = shopscan.Hint((0, 0, 80, 80), "item_s1", "甲", 33.0)
        self.assertEqual(shopscan.hint_text(h), "难5+ 33%")
        h.is_new, h.ach = True, True
        self.assertEqual(shopscan.hint_text(h), "新! · 难5+ 33%")
        self.assertEqual(shopscan.hint_style(h), "new")
        h.ach = False
        self.assertEqual(shopscan.hint_text(h), "未收集 · 难5+ 33%")  # 成就已完成 / 不计入：只说明没获得过
        h.is_new, h.top = False, True
        self.assertEqual(shopscan.hint_text(h), "★ 难5+ 33%")
        self.assertEqual(shopscan.hint_style(h), "top")
        for d in (shopscan.HINT_RGB, shopscan.HINT_FG, shopscan.HINT_BG):
            self.assertIn("new", d)

    def test_badge_window_renders_new_text(self):
        import tkinter as tk
        try:
            root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"没有图形界面：{e}")
        root.withdraw()
        self.addCleanup(root.destroy)
        from midway.floater import SouvenirBadges
        b = SouvenirBadges(root, "TkDefaultFont", pool=2)
        h = shopscan.Hint((640, 318, 80, 80), "item_s1", "甲", 33.0, is_new=True, ach=True)
        X, Y, bw, bh, text, style, px = b.layout(h, (0, 0, 1920, 1080))
        self.assertEqual((text, style), ("新! · 难5+ 33%", "new"))
        b.show([h], (0, 0, 1920, 1080))
        self.assertEqual(b.placed[0][4], "new")
        cv = b.wins[0]["cv"]
        texts = [cv.itemcget(i, "text") for i in cv.find_all() if cv.type(i) == "text"]
        self.assertEqual(texts, ["新! · 难5+ 33%"])
        h2 = shopscan.Hint((640, 318, 80, 80), "item_s1", "甲", 33.0, is_new=False, ach=True)
        b.show([h2], (0, 0, 1920, 1080))  # 状态变了要重画
        texts = [cv.itemcget(i, "text") for i in cv.find_all() if cv.type(i) == "text"]
        self.assertEqual(texts, ["难5+ 33%"])


class WatcherBadgeTest(unittest.TestCase):
    def make(self, states):
        from midway.shopwatch import ShopWatcher
        w = ShopWatcher(SimpleNamespace(items={}, cn=lambda n: n, kind=lambda n: "souvenir", recipes=lambda n: []),
                        None, log=lambda *a: None)
        got = []
        w.souvenir_sink = got.extend
        it = iter(states)
        w_new = shopscan.new_badge
        self.addCleanup(setattr, shopscan, "new_badge", w_new)
        shopscan.new_badge = lambda img, box, where="dialog": next(it)
        return w, got

    def run_frames(self, w, n, t0=0.0, dt=0.5):
        hit = shopscan.SouvenirHit("item_s1", 0.95, (10, 10, 36, 36), (0, 0, 80, 80))
        hints = []
        for i in range(n):
            hs = [shopscan.Hint((0, 0, 80, 80), "item_s1", "甲", 33.0)]
            w._new_badges([hit], hs, lambda *a: object(), {"pending": {"item_s1"}}, t0 + i * dt)
            hints.append(hs[0])
        return hints

    def test_confirmed_absence_is_recorded_once(self):
        w, got = self.make([False] * 6)
        hints = self.run_frames(w, 6)
        self.assertEqual(got, ["item_s1"])  # 连续 3 次以上、隔了 1 秒以上才记，而且只记一次
        self.assertEqual((hints[0].is_new, hints[0].ach), (False, True))

    def test_too_quick_or_seen_badge_not_recorded(self):
        w, got = self.make([False] * 3)
        self.run_frames(w, 3, dt=0.2)  # 0.4 秒内的 3 次（可能是对话框渐显）：不记
        self.assertEqual(got, [])
        w, got = self.make([True, False, False, False, False, None])
        hints = self.run_frames(w, 6)
        self.assertEqual(got, [])  # 这次看到过「新」标记：后面再看不到也不记
        self.assertIs(hints[0].is_new, True)
        self.assertIsNone(hints[-1].is_new)

    def test_closing_dialog_resets_counts(self):
        w, got = self.make([False, False, False, False])
        self.run_frames(w, 2)
        w._sv_closed()
        self.run_frames(w, 2, t0=10.0)
        self.assertEqual(got, [])

    def test_pending_from_advice(self):
        from midway.shopwatch import ShopWatcher
        cat = SimpleNamespace(items={"item_s1": {"kind": "souvenir", "icon": "x"}}, cn=lambda n: n,
                              kind=lambda n: "souvenir", recipes=lambda n: [], meta=None)
        w = ShopWatcher(cat, None, log=lambda *a: None)
        adv = {"hero": {"npc": "npc_dota_hero_a"}, "pool_souvenirs": {"main": [{"name": "item_s1", "ach_new": True}],
                                                                       "flex": []}}
        self.assertEqual(w._souvenir_pool(adv)["pending"], {"item_s1"})


class SouvenirApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        prog = Progress(os.path.join(cls._tmp.name, "progress.json"), DEFS, ITEMS, log=lambda *a: None)
        cls.app = server.App(advisor.Catalog(GAMEDATA, TUJIAN), "T", log=lambda *a: None, progress=prog)
        cls.httpd, cls.stop = server.serve(cls.app, "127.0.0.1", 0)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.stop.set()
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls._tmp.cleanup()

    def post(self, path, obj):
        req = urllib.request.Request(self.base + path, data=json.dumps(obj).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    def test_toggle_and_auto_note(self):
        self.assertTrue(self.post("/api/progress/souvenir", {"id": "item_s2", "value": True})["ok"])
        self.assertFalse(self.post("/api/progress/souvenir", {"id": "item_nope", "value": True})["ok"])
        self.assertTrue(self.post("/api/progress", {"type": "souvenir", "id": "item_s3", "value": True})["ok"])
        self.assertEqual(self.app.note_souvenirs(["item_s1"]), ["item_s1"])  # 读屏线程确认
        adv = self.app.advice()
        sv = adv["progress"]["souvenirs"]
        self.assertEqual((sv["count"], sv["total"], sv["complete"]), (3, 3, True))
        self.assertTrue(next(r for r in adv["progress"]["achievements"] if r["id"] == ach.SOUVENIR_ALL)["auto"])
        self.assertTrue(self.post("/api/progress/souvenir", {"id": "item_s3", "value": False})["ok"])
        sv = self.app.advice()["progress"]["souvenirs"]
        self.assertEqual((sv["count"], sv["complete"]), (2, False))


if __name__ == "__main__":
    unittest.main()
