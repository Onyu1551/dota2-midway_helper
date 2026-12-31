"""商店读屏：用合成的商店画面测认图、找配件行、要画哪些框，以及后台线程的一步。不截真实屏幕。"""
import json
import os
import random
import struct
import tempfile
import unittest
import zlib
from unittest import mock

from midway import advisor, overlay, paths, shopscan, vtex
from midway.icons import IconStore
from midway.shopwatch import ShopWatcher

W, H = 960, 540  # 1080 的一半：所有布局尺寸 ×0.5
S = H / 1080
BG = (34, 26, 44)


def make_icon(seed: int, w: int = 88, h: int = 64) -> tuple[int, int, bytes]:
    """随机色块拼成的「物品图标」：8×6 个色块，彼此差别很大。"""
    rnd = random.Random(seed)
    cols = [[bytes((rnd.randrange(256), rnd.randrange(256), rnd.randrange(256), 255)) for _ in range(8)]
            for _ in range(6)]
    return w, h, b"".join(cols[y * 6 // h][x * 8 // w] for y in range(h) for x in range(w))


NAMES = ["item_fa", "item_fb", "item_fc", "item_t", "item_lim", "item_x", "item_y", "item_z", "item_w", "item_v",
         "item_q", "item_decoy", "item_lim2"]
ICONS = {n: make_icon(i + 1) for i, n in enumerate(NAMES)}
ICONS["item_fb_dc"] = ICONS["item_fb"]  # 活动版和原版用同一张图标


def item(cn, cost, parts=None, scroll=0):
    return {"cn": cn, "en": cn, "cost": cost, "kind": "item", "purchasable": True, "custom": False, "icon": "vpk:x",
            "recipes": [{"parts": parts, "scroll": scroll, "recipe_item": "item_recipe_x"}] if parts else [],
            "into": []}


def gamedata():
    items = {
        "item_fa": item("成品甲", 0, ["item_x", "item_y"]),
        "item_fb": item("成品乙", 0, ["item_z", "item_w"]),
        "item_fc": item("成品丙", 0, ["item_x", "item_v"]),
        "item_t": item("目标", 0, ["item_x", "item_q"], 100),
        "item_lim": item("特惠", 900),
        "item_lim2": item("特惠二", 700),
        "item_decoy": item("别处的图标", 300),
    }
    for n, c in (("item_x", 500), ("item_y", 300), ("item_z", 400), ("item_w", 350), ("item_v", 200), ("item_q", 600)):
        items[n] = item(n[-1].upper() + "件", c)
    for name, it in items.items():
        for r in it["recipes"]:
            for p in r["parts"]:
                items[p]["into"].append(name)
    pools = {"hero_t": {"npc": "npc_dota_hero_t", "items": ["item_fa", "item_fb", "item_fc", "item_t"],
                        "antiques": [], "souvenirs": [], "flex_souvenirs": []}}
    shop = {"limited": {"items": ["item_lim", "item_lim2"], "discount_pct": 20}}
    return {"items": items, "heroes": {"npc_dota_hero_t": {"cn": "测试英雄", "en": "T"}}, "pools": pools, "shop": shop}


class Canvas:
    """合成画面：RGB，纯色底。"""

    def __init__(self, w=W, h=H):
        self.w, self.h = w, h
        self.px = bytearray(bytes(BG) * (w * h))

    def paste(self, name: str, x: float, y: float, height: float, icon=None):
        iw, ih, rgba = vtex.resize(*(icon or ICONS[name]), round(height))
        x, y = int(round(x)), int(round(y))
        for yy in range(ih):
            for xx in range(iw):
                o = (yy * iw + xx) * 4
                p = ((y + yy) * self.w + x + xx) * 3
                self.px[p:p + 3] = rgba[o:o + 3]
        return x, y, iw, ih

    def image(self):
        return shopscan.Image(self.w, self.h, bytes(self.px), "rgb")

    def shade(self, rect, bright: float, gray: bool = False):
        """模拟游戏样式表的 brightness（乘亮度）和 wash-color: gray（变灰）。"""
        x, y, w, h = rect
        for yy in range(y, y + h):
            for xx in range(x, x + w):
                p = (yy * self.w + xx) * 3
                r, g, b = self.px[p:p + 3]
                if gray:
                    r = g = b = 0.299 * r + 0.587 * g + 0.114 * b
                self.px[p:p + 3] = bytes(min(255, int(c * bright + 0.5)) for c in (r, g, b))

    def cover(self, rect):
        """一块纯色挡住（比如鼠标悬停弹出的说明）。"""
        x, y, w, h = rect
        for yy in range(y - 2, y + h + 2):
            p = (yy * self.w + x - 2) * 3
            self.px[p:p + (w + 4) * 3] = bytes((90, 90, 96)) * (w + 4)


def shop_canvas(decoy=True):
    """三栏商店 + 右边一件限时特惠，位置按 shopscan 的布局常量摆。返回 (画布, {物品: 位置})。"""
    c = Canvas()
    where = {}
    cols = [("item_fa", ["item_x", "item_y"]), ("item_fb", ["item_z", "item_w"]), ("item_fc", ["item_x", "item_v"])]
    cx0 = 252
    for i, (final, parts) in enumerate(cols):
        cx = cx0 + i * shopscan.COL_PITCH * S
        fh = shopscan.FINAL_H * S
        fw = fh * 88 / 64
        where[final] = c.paste(final, cx - fw / 2, shopscan.FINAL_Y * S, fh)
        rh = shopscan.ROW_H * S
        for k, p in enumerate(parts):
            y = shopscan.ROW_TOP * S + k * (72.5 + (40 if i == 2 else 0)) * S  # 第三栏的行带强化，更高
            where[(final, p)] = c.paste(p, cx + shopscan.ROW_DX * S - rh * 88 / 64 / 2, y, rh)
    cx = cx0 + 2 * shopscan.COL_PITCH * S + shopscan.LIM_DX * S
    rh = shopscan.ROW_H * S
    where["item_lim"] = c.paste("item_lim", cx - rh * 88 / 64 / 2, 164, rh)
    if decoy:  # 成品那一行别处的一个物品图标（比如左边的任务栏），不在栏距上，应当被排除
        where["item_decoy"] = c.paste("item_decoy", 40, shopscan.FINAL_Y * S, shopscan.FINAL_H * S)
    return c, where


def png_with_filters(w: int, h: int, rgb: bytes) -> bytes:
    """每行轮流用 5 种过滤方式编码的 RGB PNG，用来测解码。"""
    bpp, stride = 3, w * 3
    raw, prev = bytearray(), bytes(stride)
    for y in range(h):
        row = rgb[y * stride:(y + 1) * stride]
        f = y % 5
        raw.append(f)
        for i in range(stride):
            a = row[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if f == 0:
                p = 0
            elif f == 1:
                p = a
            elif f == 2:
                p = b
            elif f == 3:
                p = (a + b) >> 1
            else:
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                p = a if pa <= pb and pa <= pc else b if pb <= pc else c
            raw.append((row[i] - p) & 255)
        prev = row

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw))) + chunk(b"IEND", b""))


class FakeIcons:
    def png(self, name, height=0):
        return vtex.to_png(*ICONS[name]) if name in ICONS else None


def templates():
    return shopscan.Templates(lambda n: ICONS.get(n))


def near(a, b, tol=2.5):
    return all(abs(p - q) <= tol for p, q in zip(a, b))


class ImageTest(unittest.TestCase):
    def test_png_roundtrip_rgba_and_filters(self):
        w, h, rgba = ICONS["item_fa"]
        self.assertEqual(shopscan.png_rgba(vtex.to_png(w, h, rgba)), (w, h, rgba))
        rgb = bytes(v for i, v in enumerate(rgba) if i % 4 != 3)
        dw, dh, out = shopscan.png_rgba(png_with_filters(w, h, rgb))
        self.assertEqual((dw, dh), (w, h))
        self.assertEqual(out, rgba)  # RGB 解出来补上不透明的 alpha
        with self.assertRaises(ValueError):
            shopscan.png_rgba(b"not a png")

    def test_signature_matches_own_icon_only(self):
        c = Canvas()
        x, y, w, h = c.paste("item_fa", 100, 100, 26)
        img = c.image()
        sig = img.sig(x, y, w, h)
        t = templates()
        self.assertGreater(shopscan.score(sig, t.get("item_fa")), 0.95)
        for other in ("item_fb", "item_x", "item_q"):
            self.assertLess(shopscan.score(sig, t.get(other)), 0.6)
        self.assertIsNone(img.sig(300, 300, 40, 30))  # 纯色：没有图案可比
        self.assertIsNone(img.sig(W - 10, 10, 40, 30))  # 越界

    def test_crop_keeps_window_coordinates(self):
        c = Canvas()
        x, y, w, h = c.paste("item_fa", 100, 100, 26)
        part = c.image().crop(90, 90, 80, 60)
        self.assertEqual((part.ox, part.oy, part.w, part.h), (90, 90, 80, 60))
        self.assertGreater(shopscan.score(part.sig(x, y, w, h), templates().get("item_fa")), 0.95)
        self.assertIsNone(c.image().crop(W + 5, 0, 10, 10))


class ScannerTest(unittest.TestCase):
    def setUp(self):
        self.cat = advisor.Catalog(gamedata(), None)
        self.parts_of = shopscan.parts_lookup(self.cat)
        self.names = ["item_fa", "item_fb", "item_fc", "item_t", "item_decoy"]

    def scan(self, scanner, img, now, grabs=None, names=None, prefer=()):
        def grab(x, y, w, h):
            if grabs is not None:
                grabs.append((x, y, w, h))
            return img.crop(x, y, w, h)
        return scanner.scan(grab, W, H, names or self.names, self.parts_of, now, limited=["item_lim"], prefer=prefer)

    def test_identical_icons_prefer_needed_item(self):
        canvas, _ = shop_canvas()
        names = self.names + ["item_fb_dc"]
        plain = self.scan(shopscan.Scanner(templates()), canvas.image(), 0.0, names=names)
        self.assertEqual(plain[1].name, "item_fb")
        sc = shopscan.Scanner(templates())
        offers = self.scan(sc, canvas.image(), 0.0, names=names, prefer={"item_fb_dc"})
        self.assertEqual(offers[1].name, "item_fb_dc")
        self.assertEqual(offers[0].name, "item_fa")  # 图标不同的照常按分数认

    def test_finds_columns_rows_and_limited_offer(self):
        canvas, where = shop_canvas()
        sc = shopscan.Scanner(templates())
        offers = self.scan(sc, canvas.image(), 0.0)
        self.assertEqual([(o.kind, o.name) for o in offers],
                         [("offer", "item_fa"), ("offer", "item_fb"), ("offer", "item_fc"), ("limited", "item_lim")])
        for o in offers:
            self.assertGreater(o.score, shopscan.MATCH)
            self.assertTrue(near(o.rect, where[o.name]), (o.name, o.rect, where[o.name]))
        rows = {o.name: [(r.name, r.rect) for r in o.rows] for o in offers}
        self.assertEqual([n for n, _ in rows["item_fa"]], ["item_x", "item_y"])
        self.assertEqual([n for n, _ in rows["item_fc"]], ["item_x", "item_v"])
        for final in ("item_fa", "item_fb", "item_fc"):
            for name, rect in rows[final]:
                self.assertTrue(near(rect, where[(final, name)]), (final, name, rect))

    def test_cached_columns_and_shop_closing(self):
        canvas, _ = shop_canvas()
        sc = shopscan.Scanner(templates())
        img = canvas.image()
        self.assertEqual(len(self.scan(sc, img, 0.0)), 4)
        grabs = []
        again = self.scan(sc, img, 0.5, grabs)
        self.assertEqual([o.name for o in again], ["item_fa", "item_fb", "item_fc", "item_lim"])
        self.assertEqual(len(grabs), 1)  # 商店开着：只截记住的那几栏
        self.assertLess(grabs[0][2], W)
        blank = Canvas().image()  # 商店关了
        grabs.clear()
        self.assertEqual(self.scan(sc, blank, 0.6, grabs), [])
        self.assertEqual(len(grabs), 1)  # 离上次全宽搜索不到 FULL_EVERY：只核对了记住的位置
        self.assertEqual(self.scan(sc, blank, 0.6 + shopscan.FULL_EVERY + 0.1), [])
        self.assertEqual(sc.cols, [])

    def test_lone_icon_is_not_a_shop(self):
        c = Canvas()
        c.paste("item_fa", 300, shopscan.FINAL_Y * S, shopscan.FINAL_H * S)
        self.assertEqual(self.scan(shopscan.Scanner(templates()), c.image(), 0.0), [])

    def test_needs_and_marks(self):
        canvas, where = shop_canvas()
        offers = self.scan(shopscan.Scanner(templates()), canvas.image(), 0.0)
        st = {"hero_name": "npc_dota_hero_t", "gold": 0, "abilities": [], "items": []}
        adv = advisor.analyze(self.cat, st, ["item_t", "item_fb"])
        needs = shopscan.needs_from_advice(adv, expand=self.parts_of)
        self.assertEqual(needs["watch"], {"item_t": "目标", "item_fb": "成品乙"})
        self.assertEqual(needs["part"]["item_x"], ["目标"])
        marks = shopscan.plan_marks(offers, needs, self.cat.cn)
        got = [(m.kind, m.name, m.under) for m in marks]
        # 成品乙是关注的（金框），它下面只为它服务的配件不再重复画；甲、丙下面的 X 件是「目标」缺的
        self.assertEqual(got, [("part", "item_x", "成品甲"), ("watch", "item_fb", ""), ("part", "item_x", "成品丙")])
        self.assertTrue(near(marks[1].rect, where["item_fb"]))
        # 已经有 X 件：不再缺，只剩关注的成品乙
        adv2 = advisor.analyze(self.cat, dict(st, items=[{"name": "item_x", "loc": "inventory", "slot": "slot0"}]),
                               ["item_t", "item_fb"])
        marks2 = shopscan.plan_marks(offers, shopscan.needs_from_advice(adv2, expand=self.parts_of), self.cat.cn)
        self.assertEqual([(m.kind, m.name) for m in marks2], [("watch", "item_fb")])

    def test_candidate_names_cover_pool_trees_and_limited(self):
        adv = advisor.analyze(self.cat, {"hero_name": "npc_dota_hero_t", "items": [], "abilities": []}, ["item_t"])
        names = shopscan.candidate_names(self.cat, adv)
        for n in ("item_fa", "item_x", "item_lim", "item_t"):
            self.assertIn(n, names)
        self.assertEqual(self.parts_of("item_fa"), ["item_x", "item_y"])


class HardeningTest(unittest.TestCase):
    """按游戏样式表做的几处加固：变暗的不画框、漏掉的栏补回来、多条限时特惠的小图标、框不进截屏。"""

    def setUp(self):
        self.cat = advisor.Catalog(gamedata(), None)
        self.parts_of = shopscan.parts_lookup(self.cat)
        self.names = ["item_fa", "item_fb", "item_fc", "item_t", "item_decoy"]

    def scan(self, sc, canvas, now, limited=("item_lim",)):
        img = canvas.image()
        return sc.scan(lambda *a: img.crop(*a), canvas.w, canvas.h, self.names, self.parts_of, now, list(limited))

    def test_dimmed_rows_and_bought_offer_not_marked(self):
        canvas, where = shop_canvas()
        canvas.shade(where[("item_fa", "item_x")], 0.15)  # .ItemComponent.OwnedItem：已拥有
        canvas.shade(where[("item_fc", "item_x")], 0.7)  # .CantAfford：买不起，照样要画
        canvas.shade(where["item_lim"], 0.4, gray=True)  # .LimitedTimeOffer.Bought：买过了
        sc = shopscan.Scanner(templates())
        offers = self.scan(sc, canvas, 0.0)
        by_col = {o.name: o for o in offers}
        owned = next(r for r in by_col["item_fa"].rows if r.name == "item_x")
        poor = next(r for r in by_col["item_fc"].rows if r.name == "item_x")
        self.assertAlmostEqual(owned.lum, 0.15, delta=0.05)
        self.assertAlmostEqual(poor.lum, 0.7, delta=0.07)
        self.assertEqual([shopscan.faded(h) for h in (owned, poor)], [True, False])
        self.assertFalse(shopscan.faded(by_col["item_fb"]))  # 没动过的照常
        # 变灰以后相关系数也会掉，合成图标可能根本认不出来；认出来的话也必须算「暗了」。明暗规则单独量一下
        if "item_lim" in by_col:
            self.assertTrue(shopscan.faded(by_col["item_lim"]))
        bought = shopscan.Hit("item_lim", 0.9, where["item_lim"])
        sc._shade(canvas.image(), bought)
        self.assertAlmostEqual(bought.lum, 0.4, delta=0.05)
        self.assertLess(bought.sat, 0.1)
        self.assertTrue(shopscan.faded(bought))
        st = {"hero_name": "npc_dota_hero_t", "gold": 0, "abilities": [], "items": []}
        needs = shopscan.needs_from_advice(advisor.analyze(self.cat, st, ["item_t", "item_lim"]))
        marks = shopscan.plan_marks(offers, needs, self.cat.cn)
        self.assertEqual([(m.kind, m.name, m.under) for m in marks], [("part", "item_x", "成品丙")])

    def test_grey_wash_alone_is_caught_by_saturation(self):
        canvas, where = shop_canvas()
        canvas.shade(where["item_lim"], 1.0, gray=True)
        hit = shopscan.Hit("item_lim", 0.9, where["item_lim"])
        shopscan.Scanner(templates())._shade(canvas.image(), hit)
        self.assertGreater(hit.lum, 0.8)  # 亮度没变
        self.assertTrue(shopscan.faded(hit))  # 只是没颜色了
        plain, where2 = shop_canvas()
        ok = shopscan.Hit("item_lim", 0.9, where2["item_lim"])
        shopscan.Scanner(templates())._shade(plain.image(), ok)
        self.assertAlmostEqual(ok.lum, 1.0, delta=0.08)
        self.assertAlmostEqual(ok.sat, 1.0, delta=0.15)
        self.assertFalse(shopscan.faded(ok))

    def test_gap_between_cached_columns_is_recovered(self):
        hidden, where = shop_canvas()
        hidden.cover(where["item_fb"])  # 第一次全宽搜索时中间那栏被挡住
        sc = shopscan.Scanner(templates())
        self.assertEqual([o.name for o in self.scan(sc, hidden, 0.0) if o.kind == "offer"], ["item_fa", "item_fc"])
        clear, _ = shop_canvas()
        offers = self.scan(sc, clear, 0.5)  # 走记住的位置：两栏之间隔了两个栏距，顺手看一下空位
        self.assertEqual([o.name for o in offers if o.kind == "offer"], ["item_fa", "item_fb", "item_fc"])
        self.assertEqual(len(sc.cols), 3)
        fb = next(o for o in offers if o.name == "item_fb")
        self.assertEqual([r.name for r in fb.rows], ["item_z", "item_w"])

    def test_side_column_is_recovered(self):
        hidden, where = shop_canvas()
        hidden.cover(where["item_fc"])  # 最右边那栏被挡住
        sc = shopscan.Scanner(templates())
        self.assertEqual([o.name for o in self.scan(sc, hidden, 0.0) if o.kind == "offer"], ["item_fa", "item_fb"])
        clear, _ = shop_canvas()
        # 两边多截一个栏距去看，隔 FULL_EVERY 才做一次
        self.assertEqual(len([o for o in self.scan(sc, clear, 0.5) if o.kind == "offer"]), 2)
        offers = self.scan(sc, clear, 0.5 + shopscan.FULL_EVERY)
        self.assertEqual([o.name for o in offers if o.kind == "offer"], ["item_fa", "item_fb", "item_fc"])
        self.assertEqual([o.name for o in offers if o.kind == "limited"], ["item_lim"])

    def test_multiple_limited_offers_use_small_icons(self):
        c = Canvas()
        cx0, pitch = 252, shopscan.COL_PITCH * S
        fh = shopscan.FINAL_H * S
        for i, final in enumerate(("item_fa", "item_fb", "item_fc")):
            c.paste(final, cx0 + i * pitch - fh * 88 / 128, shopscan.FINAL_Y * S, fh)
        left = cx0 + 2 * pitch + shopscan.LIM_DX * S - shopscan.ROW_W * S / 2  # 小图标和大图标左边对齐
        small = shopscan.LIM_SMALL_H * S
        a = c.paste("item_lim", left, 160, small)
        b = c.paste("item_lim2", left, 160 + 30, small)
        offers = self.scan(shopscan.Scanner(templates()), c, 0.0, limited=("item_lim", "item_lim2"))
        lim = [o for o in offers if o.kind == "limited"]
        self.assertEqual([o.name for o in lim], ["item_lim", "item_lim2"])
        for o, want in zip(lim, (a, b)):
            self.assertTrue(near(o.rect, want), (o.rect, want))  # 大小也是小的那档

    @unittest.skipUnless(overlay.IS_WIN, "只在 Windows 上有")
    def test_frame_window_matches_floating_icon_style(self):
        """框窗口的样式和看得见的悬浮圆标一样：置顶、不抢焦点、不进任务栏、抠色透明；
        不再整窗鼠标穿透，也不设 WDA_EXCLUDEFROMCAPTURE（真机游戏里设了以后看不见框）。"""
        with mock.patch.object(overlay, "_user32") as u:
            u.GetWindowLongPtrW.return_value = overlay.WS_EX_TRANSPARENT | overlay.WS_EX_APPWINDOW
            overlay.make_frame_window(123, (255, 0, 254))
            ex = u.SetWindowLongPtrW.call_args[0][2]
            for bit in (overlay.WS_EX_LAYERED, overlay.WS_EX_NOACTIVATE, overlay.WS_EX_TOOLWINDOW,
                        overlay.WS_EX_TOPMOST):
                self.assertTrue(ex & bit, hex(bit))
            self.assertFalse(ex & overlay.WS_EX_TRANSPARENT)
            self.assertFalse(ex & overlay.WS_EX_APPWINDOW)
            u.SetLayeredWindowAttributes.assert_called_once_with(123, 0xFE00FF, 255, overlay.LWA_COLORKEY)
            u.SetWindowDisplayAffinity.assert_not_called()

    def test_scene_wide_dimming_is_not_faded(self):
        """开了 HDR、调了亮度时整屏一起变暗：跟这一屏正常的图标比，不会把正常的全当成「已拥有」。"""
        canvas, where = shop_canvas()
        canvas.shade((0, 0, W, H), 0.4)  # 整屏只剩 0.4
        canvas.shade(where[("item_fa", "item_x")], 0.15)  # 已拥有：0.4 再乘 0.15
        canvas.shade(where[("item_fc", "item_x")], 0.7)  # 买不起：0.4 × 0.7
        offers = self.scan(shopscan.Scanner(templates()), canvas, 0.0)
        ref = shopscan.scene_tone(offers)
        self.assertAlmostEqual(ref[0], 0.4, delta=0.05)
        by_col = {o.name: o for o in offers}
        owned = next(r for r in by_col["item_fa"].rows if r.name == "item_x")
        poor = next(r for r in by_col["item_fc"].rows if r.name == "item_x")
        normal = by_col["item_fb"]
        self.assertTrue(shopscan.faded(normal))  # 只按绝对亮度比：正常的也会被当成变暗
        self.assertFalse(shopscan.faded(normal, ref))  # 跟这一屏比就不会
        self.assertTrue(shopscan.faded(owned, ref))
        self.assertFalse(shopscan.faded(poor, ref))
        st = {"hero_name": "npc_dota_hero_t", "gold": 0, "abilities": [], "items": []}
        needs = shopscan.needs_from_advice(advisor.analyze(self.cat, st, ["item_t", "item_fb"]))
        skipped = []
        marks = shopscan.plan_marks(offers, needs, self.cat.cn, skipped)
        self.assertEqual([(m.kind, m.name, m.under) for m in marks],
                         [("watch", "item_fb", ""), ("part", "item_x", "成品丙")])
        self.assertEqual([(m.name, m.under) for m, _ in skipped], [("item_x", "成品甲")])
        self.assertAlmostEqual(skipped[0][1].lum, 0.06, delta=0.03)

    def test_frame_geometry_is_compact_and_clear_of_lock_button(self):
        for h, kind in ((52, "part"), (52, "watch"), (104, "watch"), (90, "part")):
            rect = (1000, 400, h * 88 / 64, h)
            X, Y, Wd, Hd, t, o = shopscan.frame_geometry(rect, kind)
            pad = 1000 - X
            self.assertEqual((pad, 400 - Y), (pad, pad))
            self.assertEqual((Wd, Hd), (round(rect[2]) + 2 * pad, h + 2 * pad))
            gap = pad - t - 2 * o
            self.assertGreaterEqual(gap, 1)  # 框在图标外面，不压进图标本身
            # 主商品图标上方到锁定按钮（.ItemLockButton）空隙约 10~12px（1080p），外扩 pad 必须留足余量
            self.assertLessEqual(pad, round(h * 0.14))
            if h >= 100:
                self.assertGreaterEqual(t, 4)  # 4K 下框线依然清楚
            px, py = shopscan.frame_probe(rect, kind)
            self.assertTrue(Y + o <= py < Y + o + t and X < px < X + Wd)  # 探测点在彩色线上
        # 紧贴的框画进画面后，缓存重扫与冷扫都不影响认图标
        cat = advisor.Catalog(gamedata(), None)
        canvas, _ = shop_canvas()
        sc = shopscan.Scanner(shopscan.Templates(lambda n: shopscan.png_rgba(FakeIcons().png(n))))
        names, parts = sorted(cat.items), shopscan.parts_lookup(cat)
        im0 = canvas.image()
        offers0 = sc.scan(lambda x, y, ww, hh: im0.crop(x, y, ww, hh), W, H, names, parts, now=1.0)
        buf = bytearray(im0.data)
        for rect, kind in ([(o.rect, "watch") for o in offers0]
                           + [(r.rect, "part") for o in offers0 for r in o.rows]):
            X, Y, Wd, Hd, t, o = shopscan.frame_geometry(rect, kind)
            for yy in range(max(0, Y), min(im0.h, Y + Hd)):
                for xx in range(max(0, X), min(im0.w, X + Wd)):
                    d = min(xx - X, X + Wd - 1 - xx, yy - Y, Y + Hd - 1 - yy)
                    if d < o or (o + t <= d < 2 * o + t):
                        col = shopscan.OUTLINE_RGB
                    elif o <= d < o + t:
                        col = shopscan.MARK_RGB[kind]
                    else:
                        continue
                    p = (yy * im0.w + xx) * im0.bpp
                    buf[p + im0.ri], buf[p + im0.gi], buf[p + im0.bi] = col
        im1 = shopscan.Image(im0.w, im0.h, bytes(buf), im0.order, im0.ox, im0.oy)
        offers1 = sc.scan(lambda x, y, ww, hh: im1.crop(x, y, ww, hh), W, H, names, parts, now=2.0)
        self.assertEqual([o.name for o in offers1], [o.name for o in offers0])
        self.assertEqual([[r.name for r in o.rows] for o in offers1], [[r.name for r in o.rows] for o in offers0])

    @unittest.skipUnless(overlay.IS_WIN, "只在 Windows 上有")
    def test_describe_window_and_z_order_helpers(self):
        self.assertEqual(overlay.describe_window(None), "没有窗口")
        self.assertIsNone(overlay.z_above(None, 1))


class WatcherTest(unittest.TestCase):
    def test_step_publishes_screen_marks(self):
        cat = advisor.Catalog(gamedata(), None)
        canvas, where = shop_canvas()
        img = canvas.image()
        rect = [(100, 50, W, H)]
        logs = []
        w = ShopWatcher(cat, FakeIcons(), log=logs.append, foreground=lambda: rect[0],
                        grab_window=lambda r: (lambda x, y, ww, hh: img.crop(x, y, ww, hh)), clock=lambda: 10.0)
        self.assertEqual(w.step(), 1.0)  # 还没有关注的物品：不截屏
        st = {"hero_name": "npc_dota_hero_t", "gold": 0, "abilities": [], "items": []}
        w.update(advisor.analyze(cat, st, ["item_fb"]))
        self.assertEqual(w.step(), 0.5)
        ver, marks = w.snapshot()
        self.assertEqual([(m.kind, m.name) for m in marks], [("watch", "item_fb")])
        x, y, ww, hh = where["item_fb"]
        self.assertTrue(near(marks[0].rect, (x + 100, y + 50, ww, hh)))  # 换成屏幕坐标
        self.assertTrue(any(line.startswith("商店读屏：成品甲、成品乙、成品丙；限时特惠 特惠") for line in logs), logs)
        # 日志里写清楚认出了哪些配件行、画了哪些框，方便排查「游戏里没看到框」
        self.assertIn("  配件行 成品甲：X件、Y件；成品乙：Z件、W件；成品丙：X件、V件", logs)
        self.assertIn("  画框 1 个：金 成品乙", logs)
        n = len(logs)
        w.step()
        self.assertEqual(len(logs), n)  # 没变化就不重复记
        w.enabled = False
        w.step()
        self.assertEqual(w.snapshot()[1], [])
        self.assertGreater(w.snapshot()[0], ver)
        w.enabled, rect[0] = True, None  # 切出了游戏
        w.step()
        self.assertEqual(w.snapshot()[1], [])

    def test_log_explains_zero_marks_and_dimmed_skips(self):
        cat = advisor.Catalog(gamedata(), None)
        canvas, where = shop_canvas()
        canvas.shade(where[("item_fa", "item_x")], 0.15)  # 已拥有的那行变暗
        img = canvas.image()
        logs = []
        w = ShopWatcher(cat, FakeIcons(), log=logs.append, foreground=lambda: (0, 0, W, H),
                        grab_window=lambda r: (lambda x, y, ww, hh: img.crop(x, y, ww, hh)), clock=lambda: 10.0)
        st = {"hero_name": "npc_dota_hero_t", "gold": 0, "abilities": [], "items": []}
        w.update(advisor.analyze(cat, st, ["item_t"]))
        w.step()
        self.assertIn("  画框 1 个：青 X件（在成品丙下面）", logs)
        skip = next(line for line in logs if line.startswith("  变暗没画 1 个"))
        self.assertIn("青 X件（在成品甲下面） 亮度 0.1", skip)
        # 关注的东西商店里一件都没有：说清楚在找什么
        logs.clear()
        w2 = ShopWatcher(cat, FakeIcons(), log=logs.append, foreground=lambda: (0, 0, W, H),
                         grab_window=lambda r: (lambda x, y, ww, hh: img.crop(x, y, ww, hh)), clock=lambda: 10.0)
        w2.update(advisor.analyze(cat, st, ["item_q"]))
        w2.step()
        self.assertIn("  画框 0 个：商店里没有要找的东西（关注的和缺的：Q件）", logs)


HAVE_GAME = os.path.isfile(paths.GAMEDATA_JSON) and bool(paths.dota_dir())


@unittest.skipUnless(HAVE_GAME, "需要本机的 Dota 2 游戏文件和 data/gamedata.json")
class RealIconsTest(unittest.TestCase):
    """用游戏里真实的物品图标摆一个 1080p 的商店，确认能认出来。"""

    def test_real_icons_at_1080p(self):
        with open(paths.GAMEDATA_JSON, encoding="utf-8") as f:
            data = json.load(f)
        cat = advisor.Catalog(data, None)
        with tempfile.TemporaryDirectory() as tmp:  # 图标缓存写到临时目录，不动 data/
            store = IconStore(paths.dota_dir(), data["items"], data["game"]["client_version"], root=tmp)

            def load(n):
                png = store.png(n)
                return shopscan.png_rgba(png) if png else None

            t = shopscan.Templates(load)
            hero = next(h for h in cat.heroes.values() if (h.get("pools") or {}).get("items"))
            adv = advisor.analyze(cat, {"hero_name": hero["npc"], "items": [], "abilities": []}, [])
            names = shopscan.candidate_names(cat, adv)
            self.assertGreater(len(names), 20)
            parts_of = shopscan.parts_lookup(cat)
            # 跳过和别的物品共用图标的（活动版 / 原版）和几级达贡（图标几乎一样），它们本来就只能按分数挑
            src = [data["items"][n].get("icon") for n in names]
            ok = {n for n, s in zip(names, src) if src.count(s) == 1 and not n.startswith("item_dagon")}
            finals = [n for n in names if n in ok and len(parts_of(n)) >= 2 and all(p in ok for p in parts_of(n)[:3])]
            finals = finals[:3]
            self.assertEqual(len(finals), 3)
            c = Canvas(1920, 1080)
            for i, final in enumerate(finals):
                cx = 504 + i * shopscan.COL_PITCH
                c.paste(final, cx - shopscan.FINAL_W / 2, shopscan.FINAL_Y, shopscan.FINAL_H, icon=load(final))
                for k, p in enumerate(parts_of(final)[:3]):
                    c.paste(p, cx + shopscan.ROW_DX - shopscan.ROW_W / 2, shopscan.ROW_TOP + k * 72.5,
                            shopscan.ROW_H, icon=load(p))
            img = c.image()
            offers = shopscan.Scanner(t).scan(lambda *a: img.crop(*a), 1920, 1080, names, parts_of, 0.0)
            self.assertEqual([o.name for o in offers], finals)
            for o, final in zip(offers, finals):
                self.assertEqual([r.name for r in o.rows], parts_of(final)[:3])


if __name__ == "__main__":
    unittest.main()
