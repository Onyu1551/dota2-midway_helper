"""商店读屏：认出游戏商店里正在卖的物品，给关注的成品和它还缺的东西画框。

只读屏幕上的像素（和截图一样），不读游戏内存，也不改游戏文件；只用标准库。
这个文件只有识别逻辑，可以拿图片直接测试；截屏在 screencap.py，后台线程在 shopwatch.py，画框在 floater.py。

商店界面按 1080 像素高设计，换分辨率时整体按「窗口高度 / 1080」缩放。下面的布局常量都是 1080 高度下的
像素，按实测截图量出：
  - 每栏一件商品，顶部是成品的大图标；下面一行一行列出它的配件，每行左边是配件图标。
  - 配件带强化时那一行会变高，所以配件图标的纵向位置逐栏去找；栏的横向位置也是找出来的，不假设有几栏。
认图：把候选区域缩成 16×12 的色块，和游戏文件里的物品图标比归一化相关系数（NCC）。
实测同一物品在 0.9 以上，不同物品一般不到 0.7。
"""
from __future__ import annotations

import math
import operator
import struct
import threading
import zlib
from dataclasses import dataclass, field

# ---- 布局（1080 高度下的像素）----
FINAL_Y, FINAL_W, FINAL_H = 186.0, 71.5, 52.0  # 成品图标：上边、宽、高
COL_PITCH = 302.5  # 相邻两栏的间距
ROW_DX = -92.0  # 配件图标中心相对成品图标中心的横向偏移
ROW_W, ROW_H = 62.0, 45.0  # 配件图标
ROW_TOP, ROW_BOTTOM = 294.0, 900.0  # 第一行配件图标的上边；往下找到这里为止
LIM_DX = 219.0  # 右边「限时特惠」卡片的图标中心，相对最后一栏成品图标中心的横向偏移（图标和配件图标一样大）
LIM_TOP, LIM_BOTTOM = 300.0, 760.0
Y_PAD = 10.0  # 成品图标纵向容差
EDGE = 8.0  # 截图时在图标外多留的边

# ---- 认图 ----
GW, GH = 16, 12  # 签名网格
MATCH = 0.80  # 认定是这件物品的最低分
NEAR = 0.55  # 粗搜时进入细化的最低分
KEEP = 0.72  # 记住的配件行再核对时的最低分，低于它就重新找
TIE = 0.015  # 分数差这么一点以内算分不出来（图标相同），这时优先认成关注的或缺的物品
ACT_MIN = 24  # 活动度阈值：相邻采样行平均亮度差（R+2G+B，0~1020）
FULL_EVERY = 1.5  # 没找到商店时，全宽搜索的最短间隔（秒）


# ---------------------------------------------------------------- 图像

class Image:
    """一块按行存放、没有行填充的像素。order 是每个像素里的通道顺序：GDI 截图是 'bgra'，测试图常用 'rgb'。
    (ox, oy) 是这块图左上角在游戏窗口里的坐标，下面的函数都接受窗口坐标。"""

    __slots__ = ("w", "h", "data", "bpp", "order", "ri", "gi", "bi", "ox", "oy")

    def __init__(self, w: int, h: int, data: bytes, order: str = "bgra", ox: int = 0, oy: int = 0):
        self.w, self.h, self.data, self.order = int(w), int(h), data, order
        self.bpp = len(order)
        self.ri, self.gi, self.bi = order.index("r"), order.index("g"), order.index("b")
        self.ox, self.oy = int(ox), int(oy)
        if self.w <= 0 or self.h <= 0 or len(data) < self.w * self.h * self.bpp:
            raise ValueError("像素数据不够")

    def crop(self, x: float, y: float, w: float, h: float) -> "Image | None":
        """截出窗口坐标 (x, y, w, h) 这一块（超出部分裁掉）；没有交集时返回 None。"""
        x0, y0 = max(int(x) - self.ox, 0), max(int(y) - self.oy, 0)
        x1, y1 = min(int(math.ceil(x + w)) - self.ox, self.w), min(int(math.ceil(y + h)) - self.oy, self.h)
        if x1 <= x0 or y1 <= y0:
            return None
        rows = [self.data[(yy * self.w + x0) * self.bpp:(yy * self.w + x1) * self.bpp] for yy in range(y0, y1)]
        return Image(x1 - x0, y1 - y0, b"".join(rows), self.order, self.ox + x0, self.oy + y0)

    def sig(self, x: float, y: float, w: float, h: float) -> tuple | None:
        """矩形（窗口坐标）的签名：GW×GH 个格子，每格取中心 2×2 像素的颜色之和，再归一化。
        越界或几乎是纯色时返回 None。"""
        x, y = x - self.ox, y - self.oy
        if x < 0 or y < 0 or x + w > self.w or y + h > self.h or w < GW or h < GH:
            return None
        d, bpp, stride = self.data, self.bpp, self.w * self.bpp
        ri, gi, bi = self.ri, self.gi, self.bi
        xs = [min(int(x + (i + 0.5) * w / GW - 0.5), self.w - 2) * bpp for i in range(GW)]
        out = []
        for j in range(GH):
            o0 = min(int(y + (j + 0.5) * h / GH - 0.5), self.h - 2) * stride
            o1 = o0 + stride
            for ox in xs:
                a, b = o0 + ox, o1 + ox
                a2, b2 = a + bpp, b + bpp
                out.append(d[a + ri] + d[a2 + ri] + d[b + ri] + d[b2 + ri])
                out.append(d[a + gi] + d[a2 + gi] + d[b + gi] + d[b2 + gi])
                out.append(d[a + bi] + d[a2 + bi] + d[b + bi] + d[b2 + bi])
        return _normalize(out)

    def lum_rows(self, ys: list, x0: int, x1: int) -> list[list[int]]:
        """若干行（窗口坐标）在 [x0, x1) 里每个像素的亮度近似 R+2G+B。"""
        x0, x1 = max(int(x0) - self.ox, 0), min(int(x1) - self.ox, self.w)
        out = []
        for y in ys:
            yy = min(max(int(y) - self.oy, 0), self.h - 1)
            o = (yy * self.w + x0) * self.bpp
            row = self.data[o:o + (x1 - x0) * self.bpp]
            r, g, b = row[self.ri::self.bpp], row[self.gi::self.bpp], row[self.bi::self.bpp]
            out.append(list(map(operator.add, map(operator.add, r, b), map(operator.add, g, g))))
        return out


def _normalize(v: list) -> tuple | None:
    """减去均值、除以长度。v 是 RGB 交错排列的；按通道分别看，各格之间几乎没有变化（纯色块）时返回 None，
    否则纯色块也会因为 R、G、B 三个值不同而像是有「图案」。"""
    n = len(v)
    spatial = 0.0
    for c in range(3):
        ch = v[c::3]
        k = len(ch)
        s = sum(ch)
        spatial += sum(map(operator.mul, ch, ch)) - s * s / k
    if spatial < 4.0 * n:  # 平均每格偏离不到 2（屏幕签名是 4 个像素之和，0~1020）
        return None
    m = sum(v) / n
    d = [x - m for x in v]
    norm = math.sqrt(sum(map(operator.mul, d, d)))
    inv = 1.0 / norm
    return tuple(x * inv for x in d)


def score(a: tuple | None, b: tuple | None) -> float:
    """两个签名的相关系数（-1 ~ 1）。"""
    if a is None or b is None:
        return -1.0
    return sum(map(operator.mul, a, b))


def icon_sig(w: int, h: int, rgba: bytes) -> tuple | None:
    """物品图标（RGBA）的签名：按格子做面积平均；半透明的地方按压在黑底上算。"""
    out = []
    for j in range(GH):
        y0 = j * h // GH
        y1 = max(y0 + 1, (j + 1) * h // GH)
        for i in range(GW):
            x0 = i * w // GW
            x1 = max(x0 + 1, (i + 1) * w // GW)
            r = g = b = n = 0
            for yy in range(y0, y1):
                base = yy * w * 4
                for o in range(base + x0 * 4, base + x1 * 4, 4):
                    a = rgba[o + 3]
                    r += rgba[o] * a
                    g += rgba[o + 1] * a
                    b += rgba[o + 2] * a
                    n += 1
            k = 4 / (255 * n)  # 和屏幕签名一样是 4 个像素之和的量级
            out += (r * k, g * k, b * k)
    return _normalize(out)


def png_rgba(data: bytes) -> tuple[int, int, bytes]:
    """解码 8 位、不隔行的 PNG（灰度 / RGB / 调色板 / 灰度+透明 / RGBA），返回 (宽, 高, RGBA)。"""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("不是 PNG")
    pos, idat, palette, trns = 8, [], b"", b""
    w = h = ctype = -1
    while pos + 8 <= len(data):
        n, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        pos += 12 + n
        if kind == b"IHDR":
            w, h, depth, ctype, _, _, inter = struct.unpack(">IIBBBBB", body)
            if depth != 8 or inter != 0 or ctype not in (0, 2, 3, 4, 6):
                raise ValueError(f"不支持的 PNG 格式（位深 {depth}，颜色类型 {ctype}，隔行 {inter}）")
        elif kind == b"PLTE":
            palette = body
        elif kind == b"tRNS":
            trns = body
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            break
    if w <= 0 or h <= 0:
        raise ValueError("PNG 缺少 IHDR")
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    raw = zlib.decompress(b"".join(idat))
    stride = w * bpp
    if len(raw) < h * (stride + 1):
        raise ValueError("PNG 数据不完整")
    px = bytearray(h * stride)
    prev = bytearray(stride)
    p = 0
    for y in range(h):
        f = raw[p]
        line = bytearray(raw[p + 1:p + 1 + stride])
        p += 1 + stride
        if f == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif f == 2:
            line = bytearray((a + b) & 255 for a, b in zip(line, prev))
        elif f == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
        elif f == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        elif f != 0:
            raise ValueError(f"PNG 行过滤类型 {f} 不对")
        px[y * stride:(y + 1) * stride] = line
        prev = line
    n = w * h
    out = bytearray(n * 4)
    if ctype == 6:
        out[:] = px
    elif ctype == 2:
        out[0::4], out[1::4], out[2::4] = px[0::3], px[1::3], px[2::3]
        out[3::4] = b"\xff" * n
    elif ctype == 0:
        out[0::4] = out[1::4] = out[2::4] = px
        out[3::4] = b"\xff" * n
    elif ctype == 4:
        out[0::4] = out[1::4] = out[2::4] = px[0::2]
        out[3::4] = px[1::2]
    else:  # 调色板
        for i, c in enumerate(px):
            out[i * 4:i * 4 + 3] = palette[c * 3:c * 3 + 3]
            out[i * 4 + 3] = trns[c] if c < len(trns) else 255
    return w, h, bytes(out)


class Templates:
    """物品图标签名缓存：物品名 → 签名。load(name) 返回 (宽, 高, RGBA) 或 None。线程安全。"""

    def __init__(self, load):
        self._load = load
        self._sigs: dict[str, tuple | None] = {}
        self._lock = threading.Lock()

    def get(self, name: str) -> tuple | None:
        with self._lock:
            if name in self._sigs:
                return self._sigs[name]
        try:
            got = self._load(name)
            sig = icon_sig(*got) if got else None
        except (OSError, ValueError, KeyError, zlib.error):
            sig = None
        with self._lock:
            self._sigs[name] = sig
        return sig


# ---------------------------------------------------------------- 识别

@dataclass
class Hit:
    name: str
    score: float
    rect: tuple  # (x, y, w, h)，游戏窗口坐标


@dataclass
class Offer:
    """商店的一栏：成品和认出来的配件行。kind 为 limited 时是右边的限时特惠（没有配件行）。"""
    name: str
    score: float
    rect: tuple
    rows: list = field(default_factory=list)  # [Hit]
    kind: str = "offer"


def _runs(vals: list, thr: float, min_len: float, max_gap: int) -> list[tuple[int, int]]:
    """vals 里连续不低于 thr 的区段 [起, 止)，中间断开不超过 max_gap 的合并到一起。"""
    out, start, last = [], None, -10 ** 9
    for i, v in enumerate(vals):
        if v >= thr:
            if start is None:
                start = i
            elif i - last > max_gap + 1:
                out.append((start, last + 1))
                start = i
            last = i
    if start is not None:
        out.append((start, last + 1))
    return [r for r in out if r[1] - r[0] >= min_len]


def _columns(found: list[Offer], pitch: float) -> list[Offer]:
    """商店的栏等距排列：只保留间距是栏距整数倍的那一组（至少两栏），排除画面别处碰巧像图标的东西。"""
    best: list[Offer] = []
    for a in found:
        group = []
        for o in found:
            k = (o.rect[0] - a.rect[0]) / pitch
            if abs(k - round(k)) < 0.06:
                group.append(o)
        if len(group) > len(best) or (len(group) == len(best) and
                                      sum(o.score for o in group) > sum(o.score for o in best)):
            best = group
    return sorted(best, key=lambda o: o.rect[0]) if len(best) >= 2 else []


class Scanner:
    """在游戏画面里找商店的商品。记住上次找到的栏位置：商店开着时只核对这些位置，对不上了再全宽搜索。

    grab(x, y, w, h) 截取游戏窗口里的一块，返回 Image（窗口坐标）或 None。"""

    def __init__(self, templates: Templates):
        self.t = templates
        self.size: tuple | None = None
        self.cols: list[tuple] = []  # 上次找到的成品图标位置
        self.rows: dict[tuple, list] = {}  # (成品名, 栏) → 配件行
        self.prefer: frozenset = frozenset()
        self._last_full = -1e9

    def reset(self) -> None:
        self.cols, self.rows = [], {}

    def scan(self, grab, W: int, H: int, names, parts_of, now: float, limited=(), prefer=()) -> list[Offer]:
        """names：成品可能是哪些物品；parts_of(成品名) → 它的配件行可能是哪些物品；
        limited：限时特惠可能是哪些物品（空的时候不找限时特惠）；
        prefer：图标一模一样的几件物品（比如活动版和原版的静谧之鞋）分不出来时，优先认成这些（关注的和缺的）。"""
        if self.size != (W, H):
            self.size = (W, H)
            self.reset()
        prefer = frozenset(prefer)
        if prefer != self.prefer:
            self.prefer, self.rows = prefer, {}
        s = H / 1080.0
        if self.cols:
            img = self._grab_columns(grab, s, self.cols, bool(limited))
            offers = self._check_cached(img, s, names) if img is not None else []
            if offers:
                self._fill_rows(img, s, offers, parts_of, limited)
                return offers
        if now - self._last_full < FULL_EVERY:
            return []
        self._last_full = now
        offers = self._full_search(grab, W, s, names)
        self.cols = [o.rect for o in offers]
        if offers:
            img = self._grab_columns(grab, s, self.cols, bool(limited))
            if img is not None:
                self._fill_rows(img, s, offers, parts_of, limited)
        return offers

    # ---- 截图范围 ----
    @staticmethod
    def _grab_columns(grab, s: float, cols: list[tuple], limited: bool):
        """一次截下这些栏的成品图标、配件列，以及右边的限时特惠。"""
        e = EDGE * s
        x0 = min(c[0] + c[2] / 2 + (ROW_DX - ROW_W / 2) * s for c in cols) - e
        x1 = max(c[0] + c[2] for c in cols) + e
        if limited:
            x1 = max(x1, max(c[0] + c[2] / 2 for c in cols) + (LIM_DX + ROW_W / 2) * s + e)
        y0, y1 = (FINAL_Y - Y_PAD) * s - e, ROW_BOTTOM * s + e
        return grab(int(x0), int(y0), int(x1 - x0) + 1, int(y1 - y0) + 1)

    # ---- 成品 ----
    def _best(self, sig, names) -> tuple[float, str | None]:
        best, who = -1.0, None
        if sig is None:
            return best, who
        pref, pref_who = -1.0, None
        for n in names:
            t = self.t.get(n)
            if t is not None:
                v = sum(map(operator.mul, sig, t))
                if v > best:
                    best, who = v, n
                if n in self.prefer and v > pref:
                    pref, pref_who = v, n
        if pref_who and pref >= best - TIE:
            return pref, pref_who
        return best, who

    def _refine(self, img: Image, rect: tuple, name: str, unit: float, reach: int = 3) -> Hit:
        """在 rect 附近逐个方向微调位置和大小，找相关系数最高的地方。"""
        t = self.t.get(name)
        x, y, w, h = rect
        best = score(img.sig(x, y, w, h), t)
        for _ in range(3):
            moved = False
            for dim in range(3):
                for d in range(1, reach + 1):
                    improved = False
                    for sgn in (-1, 1):
                        if dim == 0:
                            cand = (x + sgn * d * unit, y, w, h)
                        elif dim == 1:
                            cand = (x, y + sgn * d * unit, w, h)
                        else:
                            k = 1 + sgn * 0.03 * d
                            cand = (x + w * (1 - k) / 2, y + h * (1 - k) / 2, w * k, h * k)
                        v = score(img.sig(*cand), t)
                        if v > best:
                            best, (x, y, w, h), improved = v, cand, True
                    if improved:
                        moved = True
                        break
            if not moved:
                break
        return Hit(name, best, (x, y, w, h))

    def _classify(self, img: Image, rect: tuple, names, s: float) -> Hit | None:
        v, who = self._best(img.sig(*rect), names)
        if who is None or v < NEAR:
            return None
        hit = self._refine(img, rect, who, max(1.0, s))
        return hit if hit.score >= MATCH else None

    def _check_cached(self, img: Image, s: float, names) -> list[Offer]:
        out = []
        for rect in self.cols:
            hit = self._classify(img, rect, names, s)
            if hit:
                out.append(Offer(hit.name, hit.score, hit.rect))
        return out

    def _full_search(self, grab, W: int, s: float, names) -> list[Offer]:
        fw, fh, pad = FINAL_W * s, FINAL_H * s, Y_PAD * s
        y_top = FINAL_Y * s
        img = grab(0, int(y_top - pad), W, int(fh + 2 * pad) + 1)
        if img is None:
            return []
        # 活动度：在图标中间那几行逐列看纵向的亮度变化。商店底色很平，图标上的图案变化多
        n = 10
        ys = [int(y_top + fh * (0.2 + 0.6 * k / (n - 1))) for k in range(n)]
        rows = img.lum_rows(ys, img.ox, img.ox + img.w)
        act = [0] * len(rows[0])
        for a, b in zip(rows, rows[1:]):
            act = list(map(operator.add, act, map(abs, map(operator.sub, a, b))))
        found: list[Offer] = []
        for a, b in _runs(act, ACT_MIN * (n - 1), 0.5 * fw, max(2, int(3 * s))):
            length = b - a
            if length > 3.2 * fw:  # 太长：不是单个图标（比如游戏场景）
                continue
            a, b = a + img.ox, b + img.ox
            best = None
            for x in sorted({round(a - 0.04 * fw), round(a + (length - fw) / 2), round(b - 0.96 * fw)}):
                hit = self._classify(img, (x, y_top, fw, fh), names, s)
                if hit and (best is None or hit.score > best.score):
                    best = hit
            if best and not any(abs(best.rect[0] - o.rect[0]) < fw * 0.6 for o in found):
                found.append(Offer(best.name, best.score, best.rect))
        return _columns(found, COL_PITCH * s)

    # ---- 配件行、限时特惠 ----
    def _fill_rows(self, img: Image, s: float, offers: list[Offer], parts_of, limited=()) -> None:
        """给每栏填上配件行；limited 不为空时，再在最后一栏右边找限时特惠，找到就加到 offers 末尾。"""
        keep = {}
        bucket = max(8.0, 8 * s)

        def cached_or(key, find):
            got = self.rows.get(key)
            # 记住的结果核对一下：同一件商品刷新后强化不同，行高会变
            if got is None or not all(score(img.sig(*h.rect), self.t.get(h.name)) >= KEEP for h in got):
                got = find()
            keep[key] = got
            return got

        for o in offers:
            cx = o.rect[0] + o.rect[2] / 2
            o.rows = cached_or((o.name, int(cx // bucket)),
                               lambda: self._column(img, s, cx + ROW_DX * s, ROW_TOP, ROW_BOTTOM, parts_of(o.name)))
        if limited and offers:
            cx = max(o.rect[0] + o.rect[2] / 2 for o in offers) + LIM_DX * s
            for h in cached_or(("限时特惠", int(cx // bucket)),
                               lambda: self._column(img, s, cx, LIM_TOP, LIM_BOTTOM, limited)):
                offers.append(Offer(h.name, h.score, h.rect, kind="limited"))
        self.rows = keep

    def _column(self, img: Image, s: float, cx: float, top: float, bottom: float, names) -> list[Hit]:
        """在中心横坐标为 cx 的一列里，从上（1080 高度下的 top）往下找配件大小的图标，只认 names 里的物品。"""
        names = [n for n in dict.fromkeys(names) if self.t.get(n) is not None]
        if not names:
            return []
        rw, rh = ROW_W * s, ROW_H * s
        x = cx - rw / 2
        y, y_end = (top - 12) * s, bottom * s - rh
        step = max(1.0, rh / 8)
        peaks = []
        while y <= y_end:
            v, who = self._best(img.sig(x, y, rw, rh), names)
            if who and v >= NEAR:
                peaks.append((v, y, who))
            y += step
        peaks.sort(reverse=True)
        out: list[Hit] = []
        for v, py, who in peaks:
            if any(abs(py - h.rect[1]) < rh * 0.8 for h in out):
                continue
            hit = self._refine(img, (x, py, rw, rh), who, max(1.0, s))
            if hit.score >= MATCH and not any(abs(hit.rect[1] - h.rect[1]) < rh * 0.8 for h in out):
                out.append(hit)
        out.sort(key=lambda h: h.rect[1])
        return out


# ---------------------------------------------------------------- 画哪些框

@dataclass
class Mark:
    rect: tuple  # (x, y, w, h)
    kind: str  # watch：关注的物品本身（金框）；part：关注的物品路线上还缺的东西（青框）
    name: str
    cn: str
    targets: list  # 为了哪些关注的物品（中文名）
    under: str = ""  # 配件行：在哪件商品下面（中文名）


BAG = ("inventory", "backpack", "stash")


def needs_from_advice(adv: dict, expand=None) -> dict:
    """关注的物品和它们路线上还缺的东西：
    {"watch": {物品名: 中文名}, "part": {物品名: [目标中文名, …]}, "cn": {物品名: 中文名}}。
    「缺的东西」= 还要买的配件 + 还要合成的中间件。expand(物品名) → 这件东西自己的配件：
    要整件买的中间件（比如散华），它的配件（食人魔之斧）也常作为别的商品的配件行出现，一并标出来；身上已有的不算。"""
    watch, part, cn = {}, {}, {}
    owned = {it.get("name") for it in adv.get("inventory") or [] if it.get("loc") in BAG}
    entries = [e for e in adv.get("watch") or [] if not e.get("owned")]
    for e in entries:
        watch[e["name"]] = cn[e["name"]] = e.get("cn") or e["name"]
    for e in entries:
        need = [(m["name"], m.get("cn")) for m in e.get("missing") or []]
        need += [(st["name"], st.get("cn")) for st in e.get("steps") or [] if st["name"] != e["name"]]
        if expand:
            for m in e.get("missing") or []:
                need += [(p, None) for p in expand(m["name"]) if p not in owned]
        for n, c in need:
            if c:
                cn.setdefault(n, c)
            if n in watch:
                continue
            lst = part.setdefault(n, [])
            if watch[e["name"]] not in lst:
                lst.append(watch[e["name"]])
    return {"watch": watch, "part": part, "cn": cn}


def plan_marks(offers: list[Offer], needs: dict, name_of=None) -> list[Mark]:
    """要画哪些框。name_of(物品名) → 中文名；不给时用 needs 里记的中文名。
    一栏的成品已经画了框时，它下面只为同一批目标服务的配件行不再重复画框。"""
    watch, part = needs.get("watch") or {}, needs.get("part") or {}
    names = needs.get("cn") or {}

    def cn(n):
        return names.get(n) or (name_of(n) if name_of else n)

    def mark(hit, under=""):
        if hit.name in watch:
            return Mark(hit.rect, "watch", hit.name, cn(hit.name), [watch[hit.name]], under)
        if hit.name in part:
            return Mark(hit.rect, "part", hit.name, cn(hit.name), list(part[hit.name]), under)
        return None

    out = []
    for o in offers:
        top = mark(o, "限时特惠" if o.kind == "limited" else "")
        if top:
            out.append(top)
        for r in o.rows:
            m = mark(r, cn(o.name))
            if m and (m.kind == "watch" or not top or not set(m.targets) <= set(top.targets)):
                out.append(m)
    return out


def candidate_names(cat, adv: dict) -> list[str]:
    """商店里可能出现的成品：本英雄的商店池、限时特惠、关注的物品，以及它们配方树里的所有东西。
    不知道英雄的商店池时，用本模式能拿到的全部物品。"""
    roots = [p["name"] for p in adv.get("pool_items") or []]
    roots += [p["name"] for p in (adv.get("pool_antiques") or []) + (adv.get("pool_owned") or [])]
    if not roots:
        roots = sorted(cat.mode_items or ())
    roots += [x["name"] for x in (adv.get("limited") or {}).get("items") or []]
    roots += [e["name"] for e in adv.get("watch") or []]
    tree = cat._tree(roots) if roots else set()
    return sorted(n for n in tree if (cat.items.get(n) or {}).get("icon") and cat.kind(n) != "recipe")


def parts_lookup(cat):
    """成品名 → 它的配件行可能是哪些物品（所有配方的组件，去掉通配符）。"""
    def parts_of(name: str) -> list[str]:
        out = []
        for r in cat.recipes(name):
            for p in r["parts"]:
                p = p.rstrip("*")
                if p not in out and (cat.items.get(p) or {}).get("icon"):
                    out.append(p)
        return out
    return parts_of
