"""纪念品选取率角标：按游戏样式表合成事件 NPC 对话框（门奖三选一）和商店限时特惠里的纪念品，
测认图、★ 标注、和商店读屏互不误判、无关注装备也照常工作、开关、窗口化偏移、角标摆放不挡图标。不截真实屏幕。"""
import atexit
import json
import math
import os
import random
import shutil
import tempfile
import unittest

from midway import advisor, paths, shopscan, vtex
from midway.icons import IconStore
from midway.shopwatch import HOLD, ShopWatcher
from tests.test_shopscan import Canvas, FakeIcons, gamedata, make_icon, near, templates

CARD_BG = ((0x0b, 0x1d, 0x1d), (0x19, 0x40, 0x35))  # .EventOptionBackground 的渐变


def plate_icon(size: int) -> tuple[int, int, bytes]:
    """游戏里的 souvenir_background（深色金属圆盘，占 80%，外圈四个小孔）；拿不到游戏文件时画一个差不多的。"""
    if HAVE_GAME:
        p = os.path.join(paths.game_paths(paths.dota_dir())["addon"], "panorama", "images", "events", "dark_carnival",
                         "pve", "hud", "souvenir_background_png.vtex_c")
        if os.path.isfile(p):
            with open(p, "rb") as f:
                w, h, data = vtex.decode(f.read())
            w, h, rgba = shopscan.png_rgba(data) if w == 0 else (w, h, data)
            return vtex.resize(w, h, rgba, size)
    out = bytearray(size * size * 4)
    r0 = size * 0.4
    for y in range(size):
        for x in range(size):
            d = math.hypot(x + 0.5 - size / 2, y + 0.5 - size / 2)
            if d <= r0:
                v = 40 + (x * 7 + y * 3) % 23
                out[(y * size + x) * 4:(y * size + x) * 4 + 4] = bytes((v + 8, v + 4, v, 255))
    return size, size, bytes(out)


class Scene(Canvas):
    """带底纹的游戏画面：深色、有木纹一样的细条纹和噪点（对话框卡片的 woodgrain 叠加），不是纯色。"""

    def __init__(self, w, h, seed=7):
        self.w, self.h = w, h
        rnd = random.Random(seed)
        base = bytearray()
        for x in range(w):
            v = 18 + int(8 * math.sin(x / 9.0)) + rnd.randrange(6)
            base += bytes((v + 6, v + 2, v + 12))
        rows = []
        for y in range(h):
            k = (y * 37) % (3 * w)
            rows.append(bytes(base[k:] + base[:k]))
        self.px = bytearray(b"".join(rows))

    @classmethod
    def wrap(cls, canvas):
        """在已有的画布（比如合成的商店画面）上接着画纪念品。"""
        obj = cls.__new__(cls)
        obj.w, obj.h, obj.px = canvas.w, canvas.h, canvas.px
        return obj

    def rect(self, x, y, w, h, top, bottom):
        x, y, w, h = int(x), int(y), int(w), int(h)
        for yy in range(max(0, y), min(self.h, y + h)):
            t = (yy - y) / max(1, h - 1)
            c = bytes(int(a + (b - a) * t) for a, b in zip(top, bottom))
            row = bytearray(c * w)
            for xx in range(0, w, 5):  # 木纹
                d = (xx * 13 + yy * 7) % 11
                row[xx * 3:xx * 3 + 3] = bytes(min(255, v + d) for v in c)
            x0 = max(0, x)
            self.px[(yy * self.w + x0) * 3:(yy * self.w + min(self.w, x + w)) * 3] = row[(x0 - x) * 3:(min(self.w, x + w) - x) * 3]

    def blend(self, icon, x, y, mask=None):
        """把 RGBA 图按透明度叠上去；mask(xx, yy) 返回 False 的像素跳过（圆角）。"""
        iw, ih, rgba = icon
        x, y = int(round(x)), int(round(y))
        for yy in range(ih):
            if not 0 <= y + yy < self.h:
                continue
            for xx in range(iw):
                if not 0 <= x + xx < self.w or (mask and not mask(xx, yy)):
                    continue
                o = (yy * iw + xx) * 4
                a = rgba[o + 3] / 255
                if a <= 0:
                    continue
                p = ((y + yy) * self.w + x + xx) * 3
                self.px[p:p + 3] = bytes(int(rgba[o + c] * a + self.px[p + c] * (1 - a) + 0.5) for c in range(3))

    def disc(self, cx, cy, r, rgb):
        for yy in range(int(cy - r) - 1, int(cy + r) + 2):
            for xx in range(int(cx - r) - 1, int(cx + r) + 2):
                if math.hypot(xx + 0.5 - cx, yy + 0.5 - cy) <= r and 0 <= xx < self.w and 0 <= yy < self.h:
                    p = (yy * self.w + xx) * 3
                    self.px[p:p + 3] = bytes(rgb)

    def souvenir(self, icon, cx, cy, box, art_ratio=shopscan.SV_ART / shopscan.SV_BOX, border_ratio=3 / 80):
        """按样式表画一个纪念品：底板（整个 box）、黑边圆、圆形图案（图标铺满、圆角 50%）。返回图标方框。"""
        self.blend(plate_icon(int(round(box))), cx - box / 2, cy - box / 2)
        art = box * art_ratio
        self.disc(cx, cy, art / 2 + box * border_ratio, (0, 0, 0))
        w, h, rgba = icon
        side = min(w, h)
        x0, y0 = (w - side) // 2, (h - side) // 2
        sq = b"".join(rgba[((y0 + y) * w + x0) * 4:((y0 + y) * w + x0 + side) * 4] for y in range(side))
        n = int(round(art))
        img = vtex.resize(side, side, sq, n)
        r = n / 2
        self.blend(img, cx - n / 2, cy - n / 2, mask=lambda xx, yy: math.hypot(xx + 0.5 - r, yy + 0.5 - r) <= r)
        return (cx - box / 2, cy - box / 2, box, box)


def dialog_scene(icons, W=1920, H=1080, s=None, tall=True, hover=None, seed=7):
    """按 event_npc_dialog.vcss 摆一个事件 NPC 对话框：每个选项一张卡片，卡片里一个纪念品。
    tall：门奖 / 纪念品商人（选项区高 500、卡片宽 300）；否则高 430、宽 240。hover：鼠标悬停放大 2.5% 的那张。
    返回 (画面, [每个纪念品的方框])。"""
    s = s or H / 1080
    c = Scene(W, H, seed)
    n = len(icons)
    ph, cw = (500, 300) if tall else (430, 240)
    pw = 240 + (440 - 120) + n * (cw + 16)
    left = (W / s - pw) / 2
    top = 540 - 20 - ph / 2
    c.rect(left * s, top * s, pw * s, ph * s, (12, 20, 32), (6, 6, 20))  # 对话框底色
    boxes = []
    for i, icon in enumerate(icons):
        x = left + 120 + 320 + i * (cw + 16) + 8
        y = top + 24 + 8
        bh = ph - 48 - 16
        k = 1.025 if hover == i else 1.0
        cx, cy = x + cw / 2, y + bh / 2
        c.rect((cx - cw * k / 2) * s, (cy - bh * k / 2) * s, cw * k * s, bh * k * s, *CARD_BG)
        icy = top + 24 + 8 + 20 - 4 + 40
        icy = cy + (icy - cy) * k
        boxes.append(c.souvenir(icon, cx * s, icy * s, shopscan.SV_BOX * s * k))
    return c, boxes


HAVE_GAME = os.path.isfile(paths.GAMEDATA_JSON) and bool(paths.dota_dir())
_REAL: dict = {}


def real_data():
    """本机游戏数据里一个英雄的纪念品池和解码好的真实图标（整个测试只解码一次）。"""
    if not _REAL:
        with open(paths.GAMEDATA_JSON, encoding="utf-8") as f:
            data = json.load(f)
        tmp = tempfile.mkdtemp()  # 图标缓存写到临时目录，不动 data/；测试结束删掉
        atexit.register(shutil.rmtree, tmp, True)
        store = IconStore(paths.dota_dir(), data["items"], data["game"]["client_version"], root=tmp)
        pool = next(p for p in data["pools"].values() if len(p.get("souvenirs") or []) >= 10)
        names = [n for n in (pool.get("souvenirs") or []) + (pool.get("flex_souvenirs") or [])
                 if (data["items"].get(n) or {}).get("icon")]
        icons = {}
        for n in names:
            png = store.png(n)
            if png:
                icons[n] = shopscan.png_rgba(png)
        names = [n for n in names if n in icons]
        _REAL.update(data=data, npc=pool["npc"], names=names, icons=icons, tmp=tmp, store=store)
    return _REAL


def sv_templates(icons: dict):
    return shopscan.Templates(lambda n: shopscan.souvenir_crop(*icons[n]) if n in icons else None)


class FakeSvIcons:
    """图标商店：测试用的随机色块图标 + 纪念品图标。"""

    def __init__(self, extra: dict):
        self.extra = extra
        self.base = FakeIcons()

    def png(self, name, height=0):
        if name in self.extra:
            return vtex.to_png(*self.extra[name])
        return self.base.png(name, height)


SV_FAKE = {f"item_dark_carnival_relic_s{i}": make_icon(100 + i, 128, 128) for i in range(6)}


def sv_gamedata(picks=None):
    """测试用游戏数据：gamedata() 加上 6 个纪念品，英雄池里有 s0~s4（s5 不在池里）。"""
    g = gamedata()
    for i, n in enumerate(SV_FAKE):
        g["items"][n] = {"cn": f"纪念品{i}", "en": f"S{i}", "cost": 0, "kind": "souvenir", "purchasable": False,
                         "custom": True, "icon": "vpk:x", "recipes": [], "into": []}
    g["pools"]["hero_t"]["souvenirs"] = list(SV_FAKE)[:3]
    g["pools"]["hero_t"]["flex_souvenirs"] = list(SV_FAKE)[3:5]
    return g


def sv_meta(pcts):
    from midway.metastats import MetaStats
    return MetaStats({"schema": 1, "heroes": {"npc_dota_hero_t": {
        "n": 500, "n5": 40, "items": {}, "augments": {},
        "souvenirs": {n: [p, int(p * 0.4)] for n, p in pcts.items()}}}, "global": {}})


@unittest.skipUnless(HAVE_GAME, "需要本机的 Dota 2 游戏文件和 data/gamedata.json")
class RealSouvenirTest(unittest.TestCase):
    """用本机 VPK 里解码出来的真实纪念品图标，按样式表合成画面。"""

    @classmethod
    def setUpClass(cls):
        cls.r = real_data()
        cls.t = sv_templates(cls.r["icons"])

    def pick3(self, start=0):
        return self.r["names"][start:start + 3]

    def check(self, W, H, s=None, offset=None, **kw):
        names = self.pick3(kw.pop("start", 0))
        c, boxes = dialog_scene([self.r["icons"][n] for n in names], W, H, s, **kw)
        img = c.image()
        sc = shopscan.SouvenirScanner(self.t)
        got = sc.scan_dialog(lambda *a: img.crop(*a), W, H, self.r["names"], 0.0)
        self.assertEqual([h.name for h in got], names)
        for h, b in zip(got, boxes):
            self.assertTrue(near(h.box, b, tol=max(3.0, b[2] * 0.08)), (h.box, b))
        return sc, img, got

    def test_template_is_center_crop_without_plate(self):
        n = self.r["names"][0]
        icon = self.r["icons"][n]
        w, h, rgba = shopscan.souvenir_crop(*icon)
        self.assertEqual((w, h), (round(min(icon[:2]) * 2 / 3),) * 2)  # 128 的图标取中间 85×85
        self.assertTrue(all(a == 255 for a in rgba[3::4]))

    def test_pool_icons_are_distinguishable(self):
        sigs = [self.t.get(n) for n in self.r["names"]]
        worst = max(shopscan.score(a, b) for i, a in enumerate(sigs) for b in sigs[i + 1:])
        self.assertLess(worst, shopscan.MATCH)

    def test_1080p_door_prize(self):
        sc, img, got = self.check(1920, 1080)
        # 再扫一次：只核对记住的位置
        again = sc.scan_dialog(lambda *a: img.crop(*a), 1920, 1080, self.r["names"], 0.5)
        self.assertEqual([h.name for h in again], [h.name for h in got])

    def test_4k_borderless(self):
        self.check(3840, 2160, start=3)

    def test_720p_windowed_and_other_npc_layout(self):
        self.check(1280, 720, tall=False, start=6)

    def test_hovered_option_still_found(self):
        self.check(1920, 1080, hover=1, start=9)

    def test_shop_screen_is_not_a_souvenir_dialog(self):
        from tests.test_windowed import windowed_shop
        c, _ = windowed_shop(1920, 1080)
        img = c.image()
        got = shopscan.SouvenirScanner(self.t).scan_dialog(lambda *a: img.crop(*a), 1920, 1080, self.r["names"], 0.0)
        self.assertEqual(got, [])

    def test_dialog_is_not_a_shop(self):
        names = self.pick3()
        c, _ = dialog_scene([self.r["icons"][n] for n in names])
        img = c.image()
        cat = advisor.Catalog(self.r["data"], None)
        adv = advisor.analyze(cat, {"hero_name": self.r["npc"], "items": [], "abilities": []}, [])
        items = shopscan.candidate_names(cat, adv)  # 商店读屏用的候选：本英雄商店池的装备
        store = self.r["store"]

        def load(n):
            png = store.png(n)
            return shopscan.png_rgba(png) if png else None

        offers = shopscan.Scanner(shopscan.Templates(load)).scan(lambda *a: img.crop(*a), 1920, 1080, items,
                                                                 shopscan.parts_lookup(cat), 0.0)
        self.assertEqual(offers, [])


class SouvenirScanTest(unittest.TestCase):
    """随机色块当纪念品图标（不需要游戏文件）。"""

    def setUp(self):
        self.t = sv_templates(SV_FAKE)
        self.names = list(SV_FAKE)

    def scan(self, img, W, H, now=0.0, sc=None):
        sc = sc or shopscan.SouvenirScanner(self.t)
        return sc, sc.scan_dialog(lambda *a: img.crop(*a), W, H, self.names, now)

    def test_finds_three_options(self):
        c, boxes = dialog_scene([SV_FAKE[n] for n in self.names[:3]], 960, 540)
        _, got = self.scan(c.image(), 960, 540)
        self.assertEqual([h.name for h in got], self.names[:3])
        self.assertTrue(all(h.where == "dialog" for h in got))

    def test_full_search_throttled_and_cleared_after_close(self):
        c, _ = dialog_scene([SV_FAKE[n] for n in self.names[:3]], 960, 540)
        img = c.image()
        sc, got = self.scan(img, 960, 540)
        self.assertEqual(len(got), 3)
        blank = Scene(960, 540).image()
        self.assertEqual(self.scan(blank, 960, 540, 0.2, sc)[1], [])  # 界面关了
        self.assertEqual(self.scan(img, 960, 540, 0.4, sc)[1], [])  # 全宽搜索还在节流
        self.assertEqual(len(self.scan(img, 960, 540, 2.0, sc)[1]), 3)

    def test_lone_lookalike_needs_high_score(self):
        hits = [shopscan.SouvenirHit("a", 0.83, (100, 100, 20, 20), (0, 0, 40, 40))]
        self.assertEqual(shopscan._sv_group(hits, 158, 27), [])
        hits[0].score = 0.93
        self.assertEqual(len(shopscan._sv_group(hits, 158, 27)), 1)

    def test_resize_invalidates_cache(self):
        c, _ = dialog_scene([SV_FAKE[n] for n in self.names[:3]], 960, 540)
        sc, got = self.scan(c.image(), 960, 540)
        c2, _ = dialog_scene([SV_FAKE[n] for n in self.names[:3]], 1280, 720)
        _, got2 = self.scan(c2.image(), 1280, 720, 0.3, sc)  # 窗口改了大小：马上重新搜，不等节流
        self.assertEqual(len(got2), 3)
        self.assertGreater(got2[0].box[2], got[0].box[2])

    def test_limited_offer_souvenir_in_shop(self):
        from tests.test_shopscan import S, W, H, shop_canvas
        from tests.test_windowed import windowed_shop
        W, H, S = 1920, 1080, 1.0  # 限时特惠里的纪念品图案只有 36px（1080p），720p 以下太小认不准
        c, where = windowed_shop(W, H)
        cx = 504 + 2 * shopscan.COL_PITCH + shopscan.LIM_DX
        left = cx - shopscan.ROW_W / 2
        box = shopscan.SV_LIM_BOX
        c.paste("item_lim", left, 330, shopscan.ROW_H)  # 第一条是普通装备
        img0 = c.image()
        cat = advisor.Catalog(gamedata(), None)
        offers = shopscan.Scanner(templates()).scan(
            lambda *a: img0.crop(*a), W, H, ["item_fa", "item_fb", "item_fc"], shopscan.parts_lookup(cat), 0.0,
            ["item_lim"])
        self.assertEqual(len([o for o in offers if o.kind == "offer"]), 3)
        sc = shopscan.SouvenirScanner(self.t)
        self.assertEqual(sc.scan_limited(lambda *a: img0.crop(*a), S, offers, self.names, 0.0), [])
        # 第二条限时特惠是纪念品（56px 圆形容器，和普通图标一样靠左）
        y = 430
        Scene.wrap(c).souvenir(SV_FAKE[self.names[4]], left + box / 2, y + box / 2, box,
                               shopscan.SV_LIM_ART / shopscan.SV_LIM_BOX, 2 / 56)
        img = c.image()
        offers = shopscan.Scanner(templates()).scan(
            lambda *a: img.crop(*a), W, H, ["item_fa", "item_fb", "item_fc"], shopscan.parts_lookup(cat), 0.0,
            ["item_lim"])
        self.assertEqual([o.name for o in offers if o.kind == "limited"], ["item_lim"])  # 纪念品不会被当成装备
        got = sc.scan_limited(lambda *a: img.crop(*a), S, offers, self.names, 5.0)
        self.assertEqual([(h.name, h.where) for h in got], [(self.names[4], "shop")])
        self.assertTrue(near(got[0].box, (left, y, box, box), tol=3), got[0].box)


class HintTest(unittest.TestCase):
    def hit(self, name, x):
        return shopscan.SouvenirHit(name, 0.95, (x + 13, 113, 54, 54), (x, 100, 80, 80))

    def test_star_on_highest_and_ties(self):
        picks = {"a": {"n5_pct": 64.2, "scope": "hero"}, "b": {"n5_pct": 33.0, "scope": "hero"},
                 "c": {"n5_pct": 0.0, "scope": "hero"}}
        hs = shopscan.plan_hints([self.hit("a", 0), self.hit("b", 316), self.hit("c", 632)], picks.get,
                                 {"a": "船长舵轮", "b": "铁帆弯刀", "c": "小船"}.get, offset=(100, 50))
        self.assertEqual([shopscan.hint_text(h) for h in hs], ["★ 难5+ 64%", "难5+ 33%", "难5+ 0%"])
        self.assertEqual([shopscan.hint_style(h) for h in hs], ["top", "normal", "zero"])
        self.assertEqual(hs[0].rect, (100, 150, 80, 80))  # 换成屏幕坐标
        self.assertEqual(hs[0].cn, "船长舵轮")
        picks["b"]["n5_pct"] = 64.2
        hs = shopscan.plan_hints([self.hit("a", 0), self.hit("b", 316)], picks.get)
        self.assertEqual([h.top for h in hs], [True, True])

    def test_all_zero_no_star_and_approx_marks(self):
        picks = {"a": {"n5_pct": 0.0}, "b": {"n5_pct": 12.0, "scope": "global"},
                 "c": {"n5_pct": 0.4, "scope": "hero", "low_sample": True}}
        hs = shopscan.plan_hints([self.hit("a", 0)], picks.get)
        self.assertFalse(hs[0].top)
        self.assertEqual(shopscan.hint_text(hs[0]), "难5+ 0%")
        hs = shopscan.plan_hints([self.hit("b", 0), self.hit("c", 316), self.hit("d", 632)], picks.get)
        self.assertEqual([shopscan.hint_text(h) for h in hs], ["★ 难5+ ~12%", "难5+ ~<1%", "难5+ 无数据"])

    def test_geometry_above_icon_never_covers_it(self):
        for box, (bw, bh) in [((804 - 40, 318, 80, 80), (110, 24)), ((1600, 636, 160, 160), (220, 46)),
                              ((400, 210, 53, 53), (80, 18))]:
            X, Y, above = shopscan.hint_geometry(box, bw, bh, (0, 0, 3840, 2160))
            self.assertTrue(above)
            self.assertLessEqual(Y + bh, box[1] - 3)  # 下边离图标至少 3 像素
            self.assertAlmostEqual(X + bw / 2, box[0] + box[2] / 2, delta=1)
        # 上面放不下：退到下面
        X, Y, above = shopscan.hint_geometry((10, 5, 80, 80), 110, 24, (0, 0, 1920, 1080))
        self.assertFalse(above)
        self.assertGreaterEqual(Y, 5 + 80 + 3)
        self.assertGreaterEqual(X, 0)
        # 窗口化：客户区在副屏（负坐标），角标横向收在客户区里
        X, Y, _ = shopscan.hint_geometry((-1600 + 2, 400, 60, 60), 100, 20, (-1600, 120, 1280, 720))
        self.assertGreaterEqual(X, -1600)

    def test_font_scales_with_icon(self):
        self.assertEqual(shopscan.hint_font_px(80), 16)
        self.assertEqual(shopscan.hint_font_px(160), 32)
        self.assertEqual(shopscan.hint_font_px(53), 11)
        self.assertEqual(shopscan.hint_font_px(30), 11)


class BadgeWindowTest(unittest.TestCase):
    """角标窗口池（需要 Tk；没有图形界面时跳过）。"""

    def setUp(self):
        import tkinter as tk
        try:
            self.root = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"没有图形界面：{e}")
        self.root.withdraw()
        from midway.floater import HINT_POOL, SouvenirBadges
        self.pool = HINT_POOL
        self.b = SouvenirBadges(self.root, "TkDefaultFont")

    def tearDown(self):
        self.root.destroy()

    def hints(self, size, n=3, y=318):
        out = [shopscan.Hint((640 + i * 316 * size / 80, y, size, size), f"s{i}", f"纪念品{i}", p, i == 0)
               for i, p in zip(range(n), (64.0, 33.0, 0.0, 5.0))]
        return out

    def test_pool_prebuilt_and_badges_never_cover_icons(self):
        from midway import overlay
        self.assertEqual(len(self.b.wins), self.pool)
        for size in (53, 80, 160):  # 720p 窗口化、1080p、4K
            hs = self.hints(size)
            self.b.show(hs, (0, 0, 3840, 2160))
            self.assertEqual(len(self.b.wins), self.pool)  # 不在游戏里临时建窗
            self.assertEqual(self.b.shown(), 3)
            for (X, Y, bw, bh, style), h in zip(self.b.placed, hs):
                x, y, w, hh = h.rect
                overlap = X < x + w and x < X + bw and Y < y + hh and y < Y + bh
                self.assertFalse(overlap, (X, Y, bw, bh, h.rect))
                self.assertLessEqual(Y + bh, y)
                self.assertLess(bw, 300 * size / 80)  # 不撑破卡片宽度
            self.assertEqual([p[4] for p in self.b.placed], ["top", "normal", "zero"])
        if overlay.IS_WIN:
            import ctypes
            hwnd = overlay.root_hwnd(self.b.wins[0]["top"])
            ex = ctypes.windll.user32.GetWindowLongPtrW(hwnd, overlay.GWL_EXSTYLE)
            want = overlay.WS_EX_NOACTIVATE | overlay.WS_EX_TOOLWINDOW | overlay.WS_EX_TOPMOST
            self.assertEqual(ex & want, want)
            self.assertFalse(ex & overlay.WS_EX_TRANSPARENT)  # 不整窗穿透（4K 无边框下会看不见）
        self.b.clear()
        self.assertEqual(self.b.shown(), 0)
        self.assertEqual(len(self.b.wins), self.pool)

    def test_font_bigger_at_4k_and_falls_below_at_top_edge(self):
        small = self.b.layout(self.hints(53)[0], None)
        big = self.b.layout(self.hints(160)[0], None)
        self.assertGreater(big[6], small[6])
        self.assertGreater(big[3], small[3])
        h = self.hints(80, 1, y=4)[0]
        X, Y, bw, bh, *_ = self.b.layout(h, (0, 0, 1920, 1080))
        self.assertGreaterEqual(Y, 4 + 80)  # 上面放不下：放在图标下面


class FloaterSyncTest(unittest.TestCase):
    """悬浮窗把读屏结果摆出来：开关关了、按快捷键隐藏、切出游戏时角标马上撤掉（不用真的建窗口）。"""

    def make(self, cfg_on=True):
        from types import SimpleNamespace
        from midway.floater import Floater
        hint = shopscan.Hint((100, 300, 80, 80), "s0", "纪念品0", 64.0, True)
        shop = SimpleNamespace(enabled=True, souvenir_enabled=True, rect=(0, 0, 1920, 1080),
                               snapshot=lambda: (1, []), hint_snapshot=lambda: (1, [hint]),
                               stale=lambda r: tuple(r or ()) != (0, 0, 1920, 1080))
        shown = {"marks": None, "badges": None}

        def fake(key):
            return SimpleNamespace(show=lambda xs, *a: shown.__setitem__(key, list(xs)), shown=lambda: 0,
                                   keep_on_top=lambda: None)

        fl = SimpleNamespace(shop=shop, marks=fake("marks"), badges=fake("badges"), _hidden_user=False,
                             _marks_state=None, _marks_raised=0.0, refresh=lambda: None,
                             root=SimpleNamespace(after=lambda *a: None))
        return Floater, fl, shown, hint

    def test_switch_hide_and_alt_tab(self):
        from unittest import mock
        Floater, fl, shown, hint = self.make()
        with mock.patch("midway.overlay.foreground_dota", return_value=1), \
                mock.patch("midway.screencap.client_rect", return_value=(0, 0, 1920, 1080)):
            Floater._sync_marks(fl, {}, 1.0)  # 默认打开
            self.assertEqual(shown["badges"], [hint])
            self.assertTrue(fl.shop.souvenir_enabled)
            Floater._sync_marks(fl, {"souvenir_hints": False}, 2.0)
            self.assertEqual(shown["badges"], [])
            self.assertFalse(fl.shop.souvenir_enabled)  # 读屏线程也不再认纪念品
            Floater._sync_marks(fl, {}, 3.0)
            self.assertEqual(shown["badges"], [hint])
            fl._hidden_user = True  # 快捷键隐藏
            Floater._sync_marks(fl, {}, 4.0)
            self.assertEqual(shown["badges"], [])
            fl._hidden_user = False
            Floater._sync_marks(fl, {}, 5.0)
            self.assertEqual(shown["badges"], [hint])
        from midway import overlay
        if not overlay.IS_WIN:
            return
        with mock.patch("midway.overlay.foreground_dota", return_value=1), \
                mock.patch("midway.screencap.client_rect", return_value=(50, 0, 1920, 1080)):
            Floater._sync_marks(fl, {}, 6.0)  # 窗口挪了：先撤
            self.assertEqual(shown["badges"], [])


class WatcherSouvenirTest(unittest.TestCase):
    def setUp(self):
        self.cat = advisor.Catalog(sv_gamedata(), None, sv_meta({list(SV_FAKE)[0]: 64.0, list(SV_FAKE)[1]: 33.0}))
        self.scene, self.boxes = dialog_scene([SV_FAKE[n] for n in list(SV_FAKE)[:3]], 1280, 720)
        self.img = self.scene.image()
        self.rect = [(-1600, 120, 1280, 720)]  # 副屏上的窗口化游戏
        self.now = [10.0]
        self.logs = []
        self.w = ShopWatcher(self.cat, FakeSvIcons(SV_FAKE), log=self.logs.append, foreground=lambda: self.rect[0],
                             grab_window=lambda r: (lambda x, y, ww, hh: self.img.crop(x, y, ww, hh)),
                             clock=lambda: self.now[0])
        st = {"hero_name": "npc_dota_hero_t", "gold": 0, "abilities": [], "items": []}
        self.adv = advisor.analyze(self.cat, st, [])  # 没有关注任何装备

    def test_works_without_watch_list(self):
        self.assertFalse(self.adv["watch"])
        self.w.update(self.adv)
        self.assertEqual(self.w.step(), 0.5)
        ver, hints = self.w.hint_snapshot()
        self.assertEqual([shopscan.hint_text(h) for h in hints], ["★ 难5+ 64%", "难5+ 33%", "难5+ 0%"])
        self.assertEqual(self.w.snapshot()[1], [])  # 没有商店框
        b = self.boxes[0]
        self.assertTrue(near(hints[0].rect, (b[0] - 1600, b[1] + 120, b[2], b[3]), tol=4), hints[0].rect)
        line = next(x for x in self.logs if x.startswith("纪念品选择："))
        self.assertIn("认出 3 个（纪念品0 难5+ 64%、纪念品1 难5+ 33%、纪念品2 难5+ 0%）", line)
        n = len(self.logs)
        self.w.step()
        self.assertEqual(len(self.logs), n)  # 没变化不重复记

    def test_switch_off_and_no_hero(self):
        self.w.update(self.adv)
        self.w.souvenir_enabled = False
        self.assertEqual(self.w.step(), 1.0)
        self.assertEqual(self.w.hint_snapshot()[1], [])
        self.w.souvenir_enabled = True
        self.w.step()
        self.assertEqual(len(self.w.hint_snapshot()[1]), 3)
        self.w.souvenir_enabled = False
        self.w.step()
        self.assertEqual(self.w.hint_snapshot()[1], [])
        w2 = ShopWatcher(self.cat, FakeSvIcons(SV_FAKE), log=lambda *a: None, foreground=lambda: self.rect[0],
                         grab_window=lambda r: (lambda *a: self.img.crop(*a)), clock=lambda: 10.0)
        w2.update(advisor.analyze(self.cat, {"items": [], "abilities": []}, []))  # 还不知道英雄
        self.assertEqual(w2.step(), 1.0)
        self.assertEqual(w2.hint_snapshot()[1], [])

    def test_hold_then_clear_after_close_and_window_move(self):
        self.w.update(self.adv)
        self.w.step()
        self.assertTrue(self.w.hint_snapshot()[1])
        self.assertFalse(self.w.stale(self.rect[0]))
        self.rect[0] = (-1500, 200, 1280, 720)  # 拖动了窗口
        self.assertTrue(self.w.stale(self.rect[0]))
        self.w.step()
        hints = self.w.hint_snapshot()[1]
        b = self.boxes[0]
        self.assertTrue(near(hints[0].rect, (b[0] - 1500, b[1] + 200, b[2], b[3]), tol=4))
        self.img = Scene(1280, 720).image()  # 选完了，对话框关了
        self.now[0] += 0.5
        self.w.step()
        self.assertTrue(self.w.hint_snapshot()[1])  # 短暂认不出：先留着
        self.now[0] += HOLD + 0.1
        self.w.step()
        self.assertEqual(self.w.hint_snapshot()[1], [])
        self.assertIn("纪念品选择：界面关了，角标撤下", self.logs)

    def test_shop_marks_and_souvenir_hints_do_not_mix(self):
        from tests.test_shopscan import W, H, shop_canvas
        canvas, _ = shop_canvas()
        self.img = canvas.image()
        self.rect[0] = (0, 0, W, H)
        st = {"hero_name": "npc_dota_hero_t", "gold": 0, "abilities": [], "items": []}
        self.w.update(advisor.analyze(self.cat, st, ["item_fb"]))
        self.w.step()
        self.assertEqual([m.name for m in self.w.snapshot()[1]], ["item_fb"])
        self.assertEqual(self.w.hint_snapshot()[1], [])  # 商店画面里不会认出纪念品
        self.img, _ = dialog_scene([SV_FAKE[n] for n in list(SV_FAKE)[:3]], W, H)
        self.img = self.img.image()
        self.now[0] += 5
        self.w.step()
        self.assertEqual(self.w.snapshot()[1], [])  # 对话框不是商店：框撤掉
        self.assertEqual(len(self.w.hint_snapshot()[1]), 3)

    def test_fallback_to_all_souvenirs_when_hero_pool_missing(self):
        g = sv_gamedata()
        g["pools"]["hero_t"]["souvenirs"] = g["pools"]["hero_t"]["flex_souvenirs"] = []
        cat = advisor.Catalog(g, None, sv_meta({}))
        self.img, _ = dialog_scene([SV_FAKE[n] for n in list(SV_FAKE)[3:6]], 1280, 720)
        self.img = self.img.image()
        w = ShopWatcher(cat, FakeSvIcons(SV_FAKE), log=lambda *a: None, foreground=lambda: self.rect[0],
                        grab_window=lambda r: (lambda *a: self.img.crop(*a)), clock=lambda: 10.0)
        w.update(advisor.analyze(cat, {"hero_name": "npc_dota_hero_t", "items": [], "abilities": []}, []))
        w.step()
        self.assertEqual([h.name for h in w.hint_snapshot()[1]], list(SV_FAKE)[3:6])


if __name__ == "__main__":
    unittest.main()
