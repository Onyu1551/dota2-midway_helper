"""商店读屏：认出游戏商店里正在卖的物品，给关注的成品和它还缺的东西画框，给主商品和限时特惠装备算通关局选取率角标；
认出纪念品选项（事件 NPC 对话框、商店限时特惠），给选取率角标定位置和内容（文件末尾「纪念品选取率」「角标」两节）。

只读屏幕上的像素（和截图一样），不读游戏内存，也不改游戏文件；只用标准库。
这个文件只有识别逻辑，可以拿图片直接测试；截屏在 screencap.py，后台线程在 shopwatch.py，画框在 floater.py。

商店界面按 1080 像素高设计，换分辨率时整体按「窗口高度 / 1080」缩放（窗口化时是客户区高度，不含标题栏）。
窗口比 16:9 窄很多时（拉窄、拉高的窗口化），按高度缩放找不到商店时再按「宽度 / 1920」试一次（见 ui_scales）。下面的布局常量都是 1080 高度下的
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
# 有好几条限时特惠时图标变小（游戏样式表：.MultipleLimitedTimeOffers .OfferItemImage 高 36px，单条 46px），
# 比 _refine 能调的 ±9% 差得多，所以这一列按两种大小都找。图标在卡片里靠左，两种大小左边对齐
LIM_SMALL_H = 36.0
Y_PAD = 10.0  # 成品图标纵向容差
EDGE = 8.0  # 截图时在图标外多留的边
MAX_COLS = 6  # 商店最多几栏（基础 3 栏，祝福能加栏位）

# ---- 认图 ----
GW, GH = 16, 12  # 签名网格
MATCH = 0.80  # 认定是这件物品的最低分
NEAR = 0.55  # 粗搜时进入细化的最低分
KEEP = 0.72  # 记住的配件行再核对时的最低分，低于它就重新找
TIE = 0.015  # 分数差这么一点以内算分不出来（图标相同），这时优先认成关注的或缺的物品
# 相关系数不管明暗，所以另外比一下明暗和鲜艳程度（都是相对游戏文件里的图标）。游戏样式表里：
#   已拥有的配件行 .ItemComponent.OwnedItem 亮度 0.15；买过的限时特惠 .LimitedTimeOffer.Bought 亮度 0.4 + 灰色罩；
#   买不起的 .CantAfford 图标亮度 0.7（照样画框：攒够钱就能买）
LUM_MIN = 0.45  # 亮度低于原图标的这个比例：已拥有 / 已买，不画框
SAT_MIN = 0.45  # 鲜艳程度（彩度 / 亮度）低于原图标的这个比例：被灰色罩住，不画框
SAT_REF_MIN = 0.12  # 原图标本身就接近灰色时（彩度 / 亮度低于这个值）不比鲜艳程度
ACT_MIN = 24  # 活动度阈值：相邻采样行平均亮度差（R+2G+B，0~1020）；整屏偏暗时按对比度往下调，最低 ACT_FLOOR
ACT_FLOOR = 6
FULL_EVERY = 1.5  # 没找到商店时，全宽搜索的最短间隔（秒）
NARROW = 16 / 9 * 0.95  # 宽高比低于这个时，另外按宽度缩放试一次


def ui_scales(W: int, H: int) -> list[float]:
    """游戏界面相对 1080 高度的缩放比例，按可能性排：先按高度；窗口明显比 16:9 窄时再按宽度。"""
    out = [H / 1080.0]
    if H and W / H < NARROW:
        out.append(W / 1920.0)
    return out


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

    def tone(self, x: float, y: float, w: float, h: float) -> tuple[float, float] | None:
        """矩形（窗口坐标）在和签名相同的取样点上的平均亮度和平均彩度（最大通道减最小通道），0~255。越界返回 None。"""
        x, y = x - self.ox, y - self.oy
        if x < 0 or y < 0 or x + w > self.w or y + h > self.h or w < GW or h < GH:
            return None
        d, bpp, stride = self.data, self.bpp, self.w * self.bpp
        ri, gi, bi = self.ri, self.gi, self.bi
        xs = [min(int(x + (i + 0.5) * w / GW - 0.5), self.w - 2) * bpp for i in range(GW)]
        cells = []
        for j in range(GH):
            o0 = min(int(y + (j + 0.5) * h / GH - 0.5), self.h - 2) * stride
            o1 = o0 + stride
            for ox in xs:
                a, b = o0 + ox, o1 + ox
                a2, b2 = a + bpp, b + bpp
                cells.append(((d[a + ri] + d[a2 + ri] + d[b + ri] + d[b2 + ri]) / 4,
                              (d[a + gi] + d[a2 + gi] + d[b + gi] + d[b2 + gi]) / 4,
                              (d[a + bi] + d[a2 + bi] + d[b + bi] + d[b2 + bi]) / 4))
        return _tone(cells)

    def pixel(self, x: float, y: float) -> tuple[int, int, int] | None:
        """窗口坐标 (x, y) 处的 (R, G, B)；不在这块图里时返回 None。"""
        x, y = int(x) - self.ox, int(y) - self.oy
        if not (0 <= x < self.w and 0 <= y < self.h):
            return None
        o = (y * self.w + x) * self.bpp
        d = self.data
        return d[o + self.ri], d[o + self.gi], d[o + self.bi]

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


def _tone(cells: list) -> tuple[float, float]:
    """格子颜色 [(r, g, b), …] → (平均亮度, 平均彩度)。"""
    lum = chroma = 0.0
    for r, g, b in cells:
        lum += 0.299 * r + 0.587 * g + 0.114 * b
        chroma += max(r, g, b) - min(r, g, b)
    n = len(cells) or 1
    return lum / n, chroma / n


def icon_cells(w: int, h: int, rgba: bytes) -> list[tuple[float, float, float]]:
    """物品图标（RGBA）按 GW×GH 格子做面积平均的颜色（0~255）；半透明的地方按压在黑底上算。"""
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
            k = 1 / (255 * n)
            out.append((r * k, g * k, b * k))
    return out


def icon_sig(w: int, h: int, rgba: bytes) -> tuple | None:
    """物品图标的签名，和屏幕签名一样按「4 个像素之和」的量级算。"""
    return _normalize([v * 4 for cell in icon_cells(w, h, rgba) for v in cell])


def icon_tone(w: int, h: int, rgba: bytes) -> tuple[float, float]:
    return _tone(icon_cells(w, h, rgba))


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
    """物品图标缓存：物品名 → (签名, 明暗)。load(name) 返回 (宽, 高, RGBA) 或 None。线程安全。"""

    def __init__(self, load):
        self._load = load
        self._items: dict[str, tuple] = {}
        self._lock = threading.Lock()

    def _entry(self, name: str) -> tuple:
        with self._lock:
            got = self._items.get(name)
        if got is not None:
            return got
        try:
            icon = self._load(name)
            if icon:
                cells = icon_cells(*icon)
                got = (_normalize([v * 4 for cell in cells for v in cell]), _tone(cells))
            else:
                got = (None, None)
        except (OSError, ValueError, KeyError, zlib.error):
            got = (None, None)
        with self._lock:
            self._items[name] = got
        return got

    def get(self, name: str) -> tuple | None:
        """签名；拿不到图标时返回 None。"""
        return self._entry(name)[0]

    def tone(self, name: str) -> tuple[float, float] | None:
        """原图标的 (平均亮度, 平均彩度)。"""
        return self._entry(name)[1]


# ---------------------------------------------------------------- 识别

@dataclass
class Hit:
    name: str
    score: float
    rect: tuple  # (x, y, w, h)，游戏窗口坐标
    lum: float = 1.0  # 亮度 / 原图标亮度
    sat: float | None = None  # 鲜艳程度 / 原图标鲜艳程度；原图标接近灰色时不比，为 None


@dataclass
class Offer:
    """商店的一栏：成品和认出来的配件行。kind 为 limited 时是右边的限时特惠（没有配件行）。"""
    name: str
    score: float
    rect: tuple
    rows: list = field(default_factory=list)  # [Hit]
    kind: str = "offer"
    lum: float = 1.0
    sat: float | None = None


def faded(hit, ref: tuple[float, float] = (1.0, 1.0)) -> bool:
    """暗到正常的一半以下（已拥有的配件行、买过的限时特惠），或者被灰色罩住：这时不画框。
    买不起的图标只暗到 0.7，不算。ref 是这一屏正常图标的明暗（见 scene_tone），开了 HDR、调了亮度时整屏一起变，
    跟着它比，不会把正常的全当成变暗。"""
    return hit.lum < LUM_MIN * ref[0] or (hit.sat is not None and hit.sat < SAT_MIN * ref[1])


def scene_tone(offers: list) -> tuple[float, float]:
    """这一屏「正常」图标的 (亮度比, 鲜艳程度比)：取各栏成品大图标的中位数，限制在 0.25~1.6。
    游戏样式表里成品大图标不会因为已拥有、买不起而变暗（变暗的只有配件行和限时特惠），所以拿它们当基准；
    开了 HDR、调了亮度、录屏软件改了颜色时，基准跟着整屏一起变。"""
    finals = [o for o in offers if getattr(o, "kind", "offer") == "offer"]

    def median(vals):
        vals = sorted(v for v in vals if v is not None)
        if not vals:
            return 1.0
        return min(1.6, max(0.25, vals[len(vals) // 2]))

    return median(o.lum for o in finals), median(o.sat for o in finals)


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
        self.scale: float | None = None  # 上次找到商店时用的缩放比例
        self.cols: list[tuple] = []  # 上次找到的成品图标位置
        self.rows: dict[tuple, list] = {}  # (成品名, 栏) → 配件行
        self.prefer: frozenset = frozenset()
        self._last_full = -1e9
        self._last_probe = -1e9

    def reset(self) -> None:
        self.cols, self.rows = [], {}

    def scan(self, grab, W: int, H: int, names, parts_of, now: float, limited=(), prefer=()) -> list[Offer]:
        """names：成品可能是哪些物品；parts_of(成品名) → 它的配件行可能是哪些物品；
        limited：限时特惠可能是哪些物品（空的时候不找限时特惠）；
        prefer：图标一模一样的几件物品（比如活动版和原版的静谧之鞋）分不出来时，优先认成这些（关注的和缺的）。"""
        if self.size != (W, H):
            # 换了分辨率、或者窗口化时改了窗口大小：记住的位置全部作废，马上重新全宽搜索
            self.size, self.scale = (W, H), None
            self.reset()
            self._last_full = -1e9
        prefer = frozenset(prefer)
        if prefer != self.prefer:
            self.prefer, self.rows = prefer, {}
        scales = ui_scales(W, H)
        s = self.scale or scales[0]
        if self.cols:
            # 隔一会儿顺便看看记住的栏两边还有没有栏：第一次全宽搜索时，被鼠标悬停的说明挡住的那栏就漏掉了
            sides = now - self._last_probe >= FULL_EVERY and len(self.cols) < MAX_COLS
            img = self._grab_columns(grab, s, self.cols, bool(limited), wide=sides)
            offers = self._check_cached(img, s, names) if img is not None else []
            if offers:
                if sides:
                    self._last_probe = now
                self._recover(img, s, names, offers, sides)
                self._fill_rows(img, s, offers, parts_of, limited)
                return offers
        if now - self._last_full < FULL_EVERY:
            return []
        self._last_full = self._last_probe = now
        offers = []
        for s in scales:
            offers = self._full_search(grab, W, s, names)
            if offers:
                break
        self.cols = [o.rect for o in offers]
        self.scale = s if offers else None
        if offers:
            img = self._grab_columns(grab, s, self.cols, bool(limited))
            if img is not None:
                self._fill_rows(img, s, offers, parts_of, limited)
        return offers

    # ---- 截图范围 ----
    @staticmethod
    def _grab_columns(grab, s: float, cols: list[tuple], limited: bool, wide: bool = False):
        """一次截下这些栏的成品图标、配件列，以及右边的限时特惠。wide 时左右各多截一个栏距
        （右边补出一栏时，限时特惠也跟着右移一个栏距，一起截进来）。"""
        extra = COL_PITCH * s if wide else 0.0
        x0 = min(c[0] + c[2] / 2 + (ROW_DX - ROW_W / 2) * s for c in cols) - extra
        x1 = max(c[0] + c[2] for c in cols) + extra
        if limited:
            x1 = max(x1, max(c[0] + c[2] / 2 for c in cols) + extra + (LIM_DX + ROW_W / 2) * s)
        e = EDGE * s
        y0, y1 = (FINAL_Y - Y_PAD - EDGE) * s, (ROW_BOTTOM + EDGE) * s
        return grab(int(x0 - e), int(y0), int(x1 - x0 + 2 * e) + 1, int(y1 - y0) + 1)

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

    def _recover(self, img: Image, s: float, names, offers: list[Offer], sides: bool) -> None:
        """按栏距补上漏掉的栏：记住的栏之间隔了两个栏距以上时看中间的空位；sides 时再看最左、最右再往外一栏。
        找到的加进 offers 和 self.cols。"""
        pitch = COL_PITCH * s
        cols = sorted(self.cols, key=lambda r: r[0])
        cands = []
        for a, b in zip(cols, cols[1:]):
            gap = round((b[0] - a[0]) / pitch)
            cands += [(a[0] + j * pitch, a[1], a[2], a[3]) for j in range(1, gap)]
        if sides:
            cands += [(cols[0][0] - pitch, *cols[0][1:]), (cols[-1][0] + pitch, *cols[-1][1:])]
        added = False
        for rect in cands:
            if len(self.cols) >= MAX_COLS:
                break
            hit = self._classify(img, rect, names, s)
            if hit and not any(abs(hit.rect[0] - c[0]) < pitch / 2 for c in self.cols):
                self.cols.append(hit.rect)
                offers.append(Offer(hit.name, hit.score, hit.rect))
                added = True
        if added:
            self.cols.sort(key=lambda r: r[0])
            offers.sort(key=lambda o: o.rect[0])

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
        # 阈值跟着这一条的对比度走：整屏偏暗（HDR、调过亮度）时图标的变化也跟着变小，用固定阈值会一个都找不到。
        # 正常画面里还是原来的固定值
        srt = sorted(act)
        p90 = srt[int(len(srt) * 0.9)] if srt else 0
        thr = max(ACT_FLOOR * (n - 1), min(ACT_MIN * (n - 1), 0.25 * p90))
        found: list[Offer] = []
        for a, b in _runs(act, thr, 0.5 * fw, max(2, int(3 * s))):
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
                               lambda: self._column(img, s, cx, LIM_TOP, LIM_BOTTOM, limited, (ROW_H, LIM_SMALL_H))):
                offers.append(Offer(h.name, h.score, h.rect, kind="limited"))
        self.rows = keep
        # 明暗每次都重新量：买下配件后图标不动、只是变暗，相关系数看不出来
        for o in offers:
            self._shade(img, o)
            for r in o.rows:
                self._shade(img, r)

    def _shade(self, img: Image, hit) -> None:
        """量一下 hit 现在比原图标暗多少、灰多少（见 faded）。"""
        ref, got = self.t.tone(hit.name), img.tone(*hit.rect)
        if not ref or not got or ref[0] < 1.0:
            hit.lum, hit.sat = 1.0, None
            return
        hit.lum = got[0] / ref[0]
        ref_sat = ref[1] / ref[0]
        hit.sat = got[1] / got[0] / ref_sat if ref_sat >= SAT_REF_MIN and got[0] >= 1.0 else None

    def _column(self, img: Image, s: float, cx: float, top: float, bottom: float, names,
                heights=(ROW_H,)) -> list[Hit]:
        """从 1080 高度下的 top 往下找配件行那样的图标，只认 names 里的物品。图标左边对齐在 cx - ROW_W/2；
        heights 是要试的图标高度（1080 高度下），每处挑分数最高的那个大小。"""
        names = [n for n in dict.fromkeys(names) if self.t.get(n) is not None]
        if not names:
            return []
        left = cx - ROW_W * s / 2
        peaks = []
        for hh in heights:
            rh = hh * s
            rw = rh * ROW_W / ROW_H
            y, y_end = (top - 12) * s, bottom * s - rh
            step = max(1.0, rh / 8)
            while y <= y_end:
                v, who = self._best(img.sig(left, y, rw, rh), names)
                if who and v >= NEAR:
                    peaks.append((v, y, who, rw, rh))
                y += step
        peaks.sort(reverse=True)

        def near(y0: float, h0: float, y1: float, h1: float) -> bool:
            return abs(y0 - y1) < 0.8 * min(h0, h1)

        # 同一处的粗搜结果归成一组，每组每种大小只细化分数最高的一个
        groups: list[tuple[float, float, dict]] = []
        for p in peaks:
            g = next((g for g in groups if near(p[1], p[4], g[0], g[1])), None)
            if g is None:
                groups.append((p[1], p[4], {p[4]: p}))
            else:
                g[2].setdefault(p[4], p)
        out: list[Hit] = []
        for _, _, by_size in groups:
            best = None
            for v, py, who, rw, rh in by_size.values():
                hit = self._refine(img, (left, py, rw, rh), who, max(1.0, s))
                if hit.score >= MATCH and (best is None or hit.score > best.score):
                    best = hit
            if best and not any(near(best.rect[1], best.rect[3], h.rect[1], h.rect[3]) for h in out):
                out.append(best)
        out.sort(key=lambda h: h.rect[1])
        return out


# ---------------------------------------------------------------- 画哪些框

MARK_RGB = {"watch": (0xf2, 0xc9, 0x4c), "part": (0x3f, 0xe0, 0xc5)}  # 金框 = 关注的物品，青框 = 路线上还缺的
OUTLINE_RGB = (0x0b, 0x0c, 0x10)  # 彩色框线两边各描一道深色边，亮背景上也看得清


def frame_geometry(rect: tuple, kind: str) -> tuple[int, int, int, int, int, int]:
    """框窗口在屏幕上的 (X, Y, 宽, 高) 和彩色线宽 t、深色描边宽 o，都按图标大小算。
    贴近图标外缘（窄透明缝 + 紧凑线宽），既不压进图标本身影响下一帧认图，也不会向外撑太大
    挡住商品上方的锁定按钮（.ItemLockButton）、下方总价或配件卡片文字。"""
    x, y, w, h = rect
    t = max(2, round(h / 26)) + (1 if kind == "watch" else 0)
    o = 1
    gap = max(1, round(h / 36))
    pad = gap + 2 * o + t
    return round(x) - pad, round(y) - pad, round(w) + 2 * pad, round(h) + 2 * pad, t, o


def frame_probe(rect: tuple, kind: str) -> tuple[int, int]:
    """框上边彩色线正中间的一个点（屏幕坐标），用来截屏自检框到底有没有显示出来。"""
    X, Y, W, _, t, o = frame_geometry(rect, kind)
    return X + W // 2, Y + o + t // 2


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


def plan_marks(offers: list[Offer], needs: dict, name_of=None, skipped: list | None = None) -> list[Mark]:
    """要画哪些框。name_of(物品名) → 中文名；不给时用 needs 里记的中文名。
    一栏的成品已经画了框时，它下面只为同一批目标服务的配件行不再重复画框。
    skipped 不为 None 时，把「本来要画、但变暗了所以没画」的记进去：(Mark, 命中)。"""
    watch, part = needs.get("watch") or {}, needs.get("part") or {}
    names = needs.get("cn") or {}
    ref = scene_tone(offers)

    def cn(n):
        return names.get(n) or (name_of(n) if name_of else n)

    def mark(hit, under=""):
        if hit.name in watch:
            return Mark(hit.rect, "watch", hit.name, cn(hit.name), [watch[hit.name]], under)
        if hit.name in part:
            return Mark(hit.rect, "part", hit.name, cn(hit.name), list(part[hit.name]), under)
        return None

    def checked(hit, under):
        m = mark(hit, under)
        if m and faded(hit, ref):  # 暗下去的（已拥有的配件行、买过的限时特惠）不画框
            if skipped is not None:
                skipped.append((m, hit))
            return None
        return m

    out = []
    for o in offers:
        top = checked(o, "限时特惠" if o.kind == "limited" else "")
        if top:
            out.append(top)
        for r in o.rows:
            m = checked(r, cn(o.name))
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


# ---------------------------------------------------------------- 纪念品选取率（读屏认纪念品选项）
# 布局取自游戏样式表（1080 高度下的像素），游戏文件 panorama/styles/custom_game/：
#   dota_hud_dark_carnival_game_mode_event_npc_dialog.vcss_c（事件 NPC 对话框，门奖「选择你的免费纪念品！」等）
#     .EventDialogPanel 上下居中、y: -20px；#EventNPCPortraitPanel 高 430px，门奖 / 纪念品商人（crumpy_souvenir）500px；
#     .OptionsRow 上下内边距 24px；.EventOptionButton 外边距 8px，宽 240px，门奖 / 纪念品商人 300px；
#     .EventOptionImages 上外边距 20px；#EventOptionSouvenir 80×80（上下外边距 -4px），底下垫 souvenir_background
#     （深色金属圆盘，占 80%）；.SouvenirImage 宽高 100%、外边距 10px（= 60px）、圆角 50%、3px 黑边。
#     对话框上下两条边框一样高，所以选项那一块正好以 540 - 20 = 520 为中心：图标中心 y = 520 - 高/2 + 24 + 8 + 20 - 4 + 40。
#   dota_hud_dark_carnival_game_mode_shop.vcss_c（商店）：纪念品只会作为右边的限时特惠出现，
#     #OfferItemImageContainer.IsSouvenir 56×56，.OfferItemImage 外边距 8px（= 40px）、圆角 50%、2px 黑边，
#     和普通限时特惠图标（高 46px 的长方形）一样靠左对齐。
# 纪念品图标在游戏文件里是 128×128 的方图，画成圆形、压在金属圆盘上：只比图标中心 2/3 的方块（圆的内接方形以内），
# 黑边、圆盘和卡片底纹都不进来比对。
SV_BOX = 80.0  # 对话框里一个纪念品图标（含底板）的宽高
SV_ART = 54.0  # 圆形图案的直径：60 - 2×3 黑边
SV_LAYOUTS = ((358.0, 316.0), (393.0, 256.0))  # (图标中心 y, 相邻选项的间距)：门奖 / 纪念品商人；其他 NPC
SV_LIM_BOX, SV_LIM_ART = 56.0, 36.0  # 商店限时特惠里的纪念品：容器、圆形图案（40 - 2×2）
SV_INNER = 2 / 3  # 比对图标中心这么大的方块（相对圆形图案直径）
SV_PLATE = (52, 48, 44)  # 金属圆盘的平均颜色：图标有透明的地方按压在它上面算
SV_SOLO = 0.88  # 只认出一个纪念品时（没有第二个来核对间距）要求的分数
SV_MAX_RUN = 2.2  # 活动区段比一个图标宽这么多倍就不是图标（比如 NPC 的 3D 模型）


def souvenir_crop(w: int, h: int, rgba: bytes, frac: float = SV_INNER, bg=SV_PLATE) -> tuple[int, int, bytes]:
    """纪念品图标（RGBA）中心的方块：先按「铺满、保持比例」取中间的正方形，再取中间 frac 那么大；
    半透明的地方压在金属圆盘的颜色上。返回不透明的 (边长, 边长, RGBA)。"""
    side = min(w, h)
    cut = max(GW, int(round(side * frac)))
    x0, y0 = (w - cut) // 2, (h - cut) // 2
    br, bgc, bb = bg
    out = bytearray(cut * cut * 4)
    p = 0
    for y in range(y0, y0 + cut):
        o = (y * w + x0) * 4
        for _ in range(cut):
            a = rgba[o + 3]
            if a == 255:
                out[p:p + 3] = rgba[o:o + 3]
            else:
                k = a / 255
                out[p] = int(rgba[o] * k + br * (1 - k) + 0.5)
                out[p + 1] = int(rgba[o + 1] * k + bgc * (1 - k) + 0.5)
                out[p + 2] = int(rgba[o + 2] * k + bb * (1 - k) + 0.5)
            out[p + 3] = 255
            o += 4
            p += 4
    return cut, cut, bytes(out)


@dataclass
class SouvenirHit:
    name: str
    score: float
    rect: tuple  # 比对的中心方块（游戏窗口坐标）
    box: tuple  # 整个纪念品图标（含底板），角标摆在它外面
    where: str = "dialog"  # dialog：事件 NPC 对话框；shop：商店限时特惠


def _sv_box(rect: tuple, art_ratio: float) -> tuple:
    """中心方块 → 整个图标的方框（art_ratio = 图标宽 / 圆形图案直径）。"""
    x, y, w, h = rect
    cx, cy = x + w / 2, y + h / 2
    side = w / SV_INNER * art_ratio
    return (cx - side / 2, cy - side / 2, side, side)


class SouvenirScanner:
    """在游戏画面里找纪念品选项（事件 NPC 对话框）和商店限时特惠里的纪念品。
    templates 是纪念品图标中心方块的签名（见 souvenir_crop）；names 只给本英雄的纪念品池，通常二三十个。
    记住上次找到的位置：界面开着时只核对这些位置，对不上了再搜（全宽搜索最多每 FULL_EVERY 秒一次）。"""

    def __init__(self, templates: Templates):
        self.t = templates
        self._m = Scanner(templates)  # 借用它的比对和微调
        self.size: tuple | None = None
        self.found: list[SouvenirHit] = []
        self._last_full = -1e9
        self._lim_key = None
        self._lim_found: list[SouvenirHit] = []
        self._last_lim = -1e9

    def reset(self) -> None:
        self.found, self._lim_found, self._lim_key = [], [], None

    def _resize(self, W: int, H: int) -> None:
        if self.size != (W, H):  # 换了分辨率、改了窗口大小：记住的位置作废，马上重新搜
            self.size = (W, H)
            self.reset()
            self._last_full = self._last_lim = -1e9

    def _classify(self, img: Image, rect: tuple, names, s: float) -> Hit | None:
        v, who = self._m._best(img.sig(*rect), names)
        if who is None or v < NEAR:
            return None
        hit = self._m._refine(img, rect, who, max(1.0, s))
        return hit if hit.score >= MATCH else None

    def _recheck(self, grab, found: list, names, s: float) -> list[SouvenirHit]:
        """核对记住的位置。认出至少一个就算界面还开着：没认出的（比如被鼠标悬停弹出的说明挡住）先留着。"""
        e = EDGE * s
        x0 = min(h.box[0] for h in found) - e
        y0 = min(h.box[1] for h in found) - e
        x1 = max(h.box[0] + h.box[2] for h in found) + e
        y1 = max(h.box[1] + h.box[3] for h in found) + e
        img = grab(int(x0), int(y0), int(x1 - x0) + 1, int(y1 - y0) + 1)
        if img is None:
            return []
        out, seen = [], 0
        for h in found:
            hit = self._classify(img, h.rect, names, s)
            if hit:
                seen += 1
                ratio = h.box[2] / (h.rect[2] / SV_INNER)
                out.append(SouvenirHit(hit.name, hit.score, hit.rect, _sv_box(hit.rect, ratio), h.where))
            else:
                out.append(h)
        return out if seen else []

    # ---- 事件 NPC 对话框 ----
    def scan_dialog(self, grab, W: int, H: int, names, now: float) -> list[SouvenirHit]:
        self._resize(W, H)
        names = [n for n in names if self.t.get(n) is not None]
        if not names:
            return []
        if self.found:
            s = self.found[0].box[2] / SV_BOX
            got = self._recheck(grab, self.found, names, s)
            if got:
                self.found = got
                return got
            self.found = []
        if now - self._last_full < FULL_EVERY:
            return []
        self._last_full = now
        for s in ui_scales(W, H):
            got = self._dialog_search(grab, W, s, names)
            if got:
                self.found = got
                return got
        return []

    def _dialog_search(self, grab, W: int, s: float, names) -> list[SouvenirHit]:
        D, box = SV_ART * s, SV_BOX * s
        q = D * SV_INNER
        ys_all = [c for c, _ in SV_LAYOUTS]
        y0 = (min(ys_all) - SV_BOX / 2 - 2 * EDGE) * s
        y1 = (max(ys_all) + SV_BOX / 2 + 2 * EDGE) * s
        img = grab(0, int(y0), W, int(y1 - y0) + 1)
        if img is None:
            return []
        for cy0, pitch in SV_LAYOUTS:
            cy = cy0 * s
            # 活动度：在圆形图案中间那几行逐列看纵向的亮度变化，找出可能是图标的区段（同商店的全宽搜索）
            n = 8
            ys = [int(cy + D * (-0.3 + 0.6 * k / (n - 1))) for k in range(n)]
            rows = img.lum_rows(ys, img.ox, img.ox + img.w)
            act = [0] * len(rows[0])
            for a, b in zip(rows, rows[1:]):
                act = list(map(operator.add, act, map(abs, map(operator.sub, a, b))))
            srt = sorted(act)
            p90 = srt[int(len(srt) * 0.9)] if srt else 0
            thr = max(ACT_FLOOR * (n - 1), min(ACT_MIN * (n - 1), 0.25 * p90))
            hits: list[SouvenirHit] = []
            for a, b in _runs(act, thr, 0.5 * D, max(2, int(3 * s))):
                if b - a > SV_MAX_RUN * box:
                    continue
                mx = (a + b) / 2 + img.ox
                best = None
                for dx in (0.0, -0.12 * D, 0.12 * D):
                    for dy in (0.0, -0.12 * D, 0.12 * D):
                        rect = (mx + dx - q / 2, cy + dy - q / 2, q, q)
                        v, who = self._m._best(img.sig(*rect), names)
                        if who and v >= NEAR and (best is None or v > best[0]):
                            best = (v, who, rect)
                if best:
                    hit = self._m._refine(img, best[2], best[1], max(1.0, s))
                    if hit.score >= MATCH:
                        hits.append(SouvenirHit(hit.name, hit.score, hit.rect, _sv_box(hit.rect, SV_BOX / SV_ART)))
            got = _sv_group(hits, pitch * s, D)
            if got:
                return got
        return []

    # ---- 商店限时特惠 ----
    def scan_limited(self, grab, s: float, offers: list, names, now: float) -> list[SouvenirHit]:
        """商店开着时（offers 是 Scanner 认出的商品），在右边限时特惠那一列找纪念品。"""
        finals = [o for o in offers if getattr(o, "kind", "offer") == "offer"]
        names = [n for n in names if self.t.get(n) is not None]
        if not finals or not names:
            return []
        cx = max(o.rect[0] + o.rect[2] / 2 for o in finals) + LIM_DX * s
        ccx = cx - ROW_W * s / 2 + SV_LIM_BOX * s / 2  # 纪念品容器和普通限时特惠图标一样靠左对齐
        key = (int(ccx // max(8.0, 8 * s)), round(s, 3))
        if key != self._lim_key:
            self._lim_key, self._lim_found, self._last_lim = key, [], -1e9
        if self._lim_found:
            got = self._recheck(grab, self._lim_found, names, s)
            if got:
                self._lim_found = got
                return got
            self._lim_found = []
        if now - self._last_lim < 2 * FULL_EVERY:  # 没有纪念品时（最常见）也别每次都把整列搜一遍
            return []
        self._last_lim = now
        D = SV_LIM_ART * s
        q = D * SV_INNER
        box = SV_LIM_BOX * s
        top, bottom = (LIM_TOP - 12) * s, LIM_BOTTOM * s
        img = grab(int(ccx - box), int(top), int(2 * box) + 1, int(bottom - top + box) + 1)
        if img is None:
            return []
        peaks = []
        y, step = top, max(1.0, q / 3)
        while y <= bottom:
            v, who = self._m._best(img.sig(ccx - q / 2, y, q, q), names)
            if who and v >= NEAR:
                peaks.append((v, y, who))
            y += step
        peaks.sort(reverse=True)
        out: list[SouvenirHit] = []
        tried: list[float] = []
        for v, py, who in peaks:
            if any(abs(py - t) < 0.8 * q for t in tried):
                continue
            tried.append(py)
            hit = self._m._refine(img, (ccx - q / 2, py, q, q), who, max(1.0, s))
            if hit.score >= SV_SOLO and not any(abs(hit.rect[1] - h.rect[1]) < 0.8 * q for h in out):
                out.append(SouvenirHit(hit.name, hit.score, hit.rect, _sv_box(hit.rect, SV_LIM_BOX / SV_LIM_ART),
                                       "shop"))
        out.sort(key=lambda h: h.rect[1])
        self._lim_found = out
        return out


def _sv_group(hits: list[SouvenirHit], pitch: float, D: float) -> list[SouvenirHit]:
    """对话框里的选项横着等距排开、一样高：只保留间距是选项间距整数倍、上下对齐的那一组（至少两个）。
    只有一个时要分数够高（SV_SOLO），免得把游戏画面里别处碰巧像的东西当成纪念品。"""
    uniq: list[SouvenirHit] = []
    for h in sorted(hits, key=lambda h: -h.score):
        if not any(abs(h.rect[0] - u.rect[0]) < 0.6 * D for u in uniq):
            uniq.append(h)
    best: list[SouvenirHit] = []
    for a in uniq:
        group = []
        for o in uniq:
            k = (o.rect[0] - a.rect[0]) / pitch
            if abs(k - round(k)) < 0.06 and abs(o.rect[1] - a.rect[1]) < 0.25 * D:
                group.append(o)
        if len(group) > len(best) or (len(group) == len(best) and
                                      sum(o.score for o in group) > sum(o.score for o in best)):
            best = group
    if len(best) >= 2:
        return sorted(best, key=lambda h: h.rect[0])
    solo = [h for h in uniq if h.score >= SV_SOLO]
    return [max(solo, key=lambda h: h.score)] if solo else []


# ---- 角标：显示什么、摆在哪 ----
# 商店装备和纪念品共用的双层描边铭牌：最外 1 像素深黑护边（游戏背景再花也压得住）+ 内层色框 + 底色 + 居中文字。
# 样式 top = 这一组最高（★），normal = 普通，zero = 低选 / 0% / 全英雄数据或样本少，none = 没有数据
HINT_GUARD = "#05070a"  # 最外层护边
HINT_RGB = {"top": (0xe7, 0xbd, 0x5f), "normal": (0x3d, 0x54, 0x70), "zero": (0x36, 0x3d, 0x4a),
            "none": (0x36, 0x3d, 0x4a), "new": (0xff, 0xd8, 0x4a)}  # 内层色框（截屏自检比的就是它，见 hint_probe）
HINT_FG = {"top": "#ffe394", "normal": "#dbe9f8", "zero": "#8e97a8", "none": "#8e97a8", "new": "#fff3c4"}
HINT_BG = {"top": "#241c0c", "normal": "#111722", "zero": "#13161d", "none": "#13161d", "new": "#3a2a06"}
LOW_PCT = 1.0  # 选取率低于这个（显示成 0% 或 <1%）用低调的灰色铭牌
SHOP_TOP_MIN = 10.0  # 商店装备：这一组里最高的选取率至少这么多才标 ★（都很低时标了也没意义）
BASIS_LABEL = {"n5": "难5+", "win": "通关"}


@dataclass
class Hint:
    rect: tuple  # 图标的屏幕坐标 (x, y, w, h)：纪念品含底板；商店装备是认出的图标
    name: str
    cn: str
    pct: float | None  # 选取率（%），口径见 basis；没有数据时 None
    top: bool = False  # 这一组里选取率最高（纪念品 > 0，商店装备 >= SHOP_TOP_MIN）
    approx: bool = False  # 用的是全英雄数据，或者该英雄样本少
    where: str = "dialog"  # dialog / shop：纪念品；offer / limited：商店主商品 / 限时特惠装备
    basis: str = "n5"  # n5：难度 5+ 胜利构筑（纪念品）；win：全服样本该英雄通关局（商店装备）
    frame: tuple | None = None  # 这件商品同时画了关注金框 / 配件青框时，框窗口的 (X, Y, 宽, 高)：角标摆在框外
    avoid: tuple = ()  # 角标不能压住的其他方框（别的商品图标和框），上方会压到时改放下方
    is_new: bool | None = None  # 纪念品：图标右上角有「新」感叹号（之前没获得过）；None = 没看清 / 不是纪念品
    ach: bool = False  # 纪念品：还没收集、选了能推进「收集所有纪念品」成就


def pct_text(p: float | None) -> str:
    if p is None:
        return "无数据"
    if 0 < p < 1:
        return "<1%"
    return f"{round(p):d}%"


def hint_text(h: Hint, star: bool = True) -> str:
    """角标上的字：★ 难5+ 64% / 难5+ ~12%（全英雄数据或样本少）/ 难5+ 无数据；商店装备是 ★ 通关 41% / 通关 ~18%。
    纪念品图标上有「新」感叹号时前面加「新!」（还能推进「收集所有纪念品」成就时）或「未收集」（成就已完成）。"""
    num = pct_text(h.pct)
    if h.approx and h.pct is not None:
        num = "~" + num
    head = ""
    if h.is_new:
        head = ("新! · " if h.ach else "未收集 · ")
    return head + ("★ " if star and h.top else "") + BASIS_LABEL.get(h.basis, "难5+") + " " + num


def hint_style(h: Hint) -> str:
    if h.is_new:
        return "new"
    if h.pct is None:
        return "none"
    if h.top:
        return "top"
    return "zero" if h.pct < LOW_PCT or h.approx else "normal"


def plan_hints(found: list[SouvenirHit], pick_of, name_of=None, offset=(0, 0)) -> list[Hint]:
    """认出的纪念品 → 角标。pick_of(物品名) → metastats 的 souvenir 查询结果（n5_pct、scope、low_sample）；
    offset 是游戏客户区左上角的屏幕坐标。这一屏里选取率最高（且 > 0）的标 ★，并列最高的都标。"""
    out = []
    for h in found:
        p = pick_of(h.name) or {}
        pct = p.get("n5_pct")
        pct = float(pct) if isinstance(pct, (int, float)) else None
        approx = p.get("scope") == "global" or bool(p.get("low_sample"))
        x, y, w, hh = h.box
        out.append(Hint((x + offset[0], y + offset[1], w, hh), h.name, name_of(h.name) if name_of else h.name,
                        pct, False, approx, h.where))
    _star(out, 0.0)
    return out


def _star(hints: list, floor: float) -> None:
    """每组（where 相同）里选取率最高、且不低于 floor 的标 ★；并列最高的都标。"""
    for where in {h.where for h in hints}:
        group = [h for h in hints if h.where == where and h.pct is not None]
        top = max((h.pct for h in group), default=0.0)
        if top > 0 and top >= floor:
            for h in group:
                h.top = h.pct >= top - 0.05


def _near_rect(a: tuple, b: tuple, tol: float = 0.5) -> bool:
    return all(abs(p - q) <= tol for p, q in zip(a, b))


def plan_shop_hints(offers: list[Offer], pick_of, name_of=None, offset=(0, 0), marks=(), kind_of=None,
                    skipped: list | None = None) -> list[Hint]:
    """商店主商品（每栏顶上的成品）和右边限时特惠装备 → 通关局选取率角标。配件行不贴，免得商店里贴满杂音。
    pick_of(物品名) → metastats.item 的结果（win_pct、scope、low_sample）；没有记录（没收录的基础散件）时跳过不贴。
    纪念品（kind_of 返回 souvenir）由纪念品角标负责，这里跳过；买过、变暗的限时特惠也跳过。
    offset 是游戏客户区左上角的屏幕坐标；marks 是同一帧要画的框（屏幕坐标）：画了框的商品，角标摆在框外面。
    ★ 主商品和限时特惠分开比：各组最高且 >= SHOP_TOP_MIN 的标，并列的都标。skipped 不为 None 时记下跳过的物品名。"""
    ref = scene_tone(offers)
    ox, oy = offset
    frames = [(m.rect, frame_geometry(m.rect, m.kind)[:4]) for m in marks]
    avoid = [f for _, f in frames]
    for o in offers:
        avoid.append((o.rect[0] + ox, o.rect[1] + oy, o.rect[2], o.rect[3]))
        avoid += [(r.rect[0] + ox, r.rect[1] + oy, r.rect[2], r.rect[3]) for r in o.rows]
    out = []
    for o in offers:
        if o.kind not in ("offer", "limited"):
            continue
        if (kind_of and kind_of(o.name) == "souvenir") or (o.kind == "limited" and faded(o, ref)):
            if skipped is not None:
                skipped.append(o.name)
            continue
        p = pick_of(o.name) or {}
        pct = p.get("win_pct")
        if not isinstance(pct, (int, float)):
            if skipped is not None:
                skipped.append(o.name)
            continue
        rect = (o.rect[0] + ox, o.rect[1] + oy, o.rect[2], o.rect[3])
        frame = next((f for r, f in frames if _near_rect(r, rect)), None)
        mine = (rect, frame)
        out.append(Hint(rect, o.name, name_of(o.name) if name_of else o.name, float(pct), False,
                        p.get("scope") == "global" or bool(p.get("low_sample")), o.kind, "win", frame,
                        tuple(a for a in avoid if a not in mine)))
    _star(out, SHOP_TOP_MIN)
    return out


def hint_font_px(box_h: float) -> int:
    """角标字号（像素）跟着图标大小走：1080p 对话框里 16px，4K 32px，720p 窗口化 11px（不再小，免得糊）。"""
    return max(11, int(round(box_h * 0.2)))


def _overlaps(a: tuple, b: tuple) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def hint_geometry(box: tuple, bw: int, bh: int, clip: tuple | None = None, outer: tuple | None = None,
                  avoid=()) -> tuple[int, int, bool]:
    """角标窗口 (X, Y, 在上面?)：摆在图标正上方外侧，留出缝隙，绝不盖住图标（也不会被下一帧截进比对的区域）。
    outer 是这件商品的框窗口 (X, Y, 宽, 高)（同时画了关注金框 / 配件青框时）：角标摆在框的外面，不压框线。
    上面超出游戏画面顶边、或者会压到 avoid 里别的图标 / 框时，退到下方；下方也压到时仍放上方。
    clip 是游戏客户区 (x, y, 宽, 高)，横向也收在里面。缝隙按图标大小算（1080p 3 像素起）。"""
    x, y, w, h = box
    ux, uy, uw, uh = outer or box
    gap = max(3, int(round(h * 0.06)))
    X = int(round(ux + uw / 2 - bw / 2))
    if clip:
        X = max(clip[0], min(X, clip[0] + clip[2] - bw))
    up = int(math.floor(uy)) - gap - bh
    down = int(math.ceil(uy + uh)) + gap

    def blocked(Y):
        return any(_overlaps((X, Y, bw, bh), a) for a in avoid)

    above = not (clip and up < clip[1])
    if above and blocked(up) and not blocked(down) and not (clip and down + bh > clip[1] + clip[3]):
        above = False
    return X, (up if above else down), above


def hint_probe(X: int, Y: int, bw: int) -> tuple[int, int]:
    """角标内层色框上边正中间的一个点（屏幕坐标；最外 1 像素是深黑护边），用来截屏自检角标有没有显示出来。"""
    return X + bw // 2, Y + 1


# ---------------------------------------------------------------- 纪念品「新」感叹号（.NewSouvenirBadge）
# 游戏样式表（1080 高度下的像素）：
#   dota_hud_dark_carnival_game_mode_event_npc_dialog.vcss_c（事件 NPC 选纪念品）：
#     #EventOptionSouvenir .NewSouvenirBadge{horizontal-align: right; vertical-align: top; width: 24px; height: 24px;
#       opacity-brush: gradient(linear, 0% 0%, 0% 90%, from(#f7dbb3), to(#ab9f80)); img-shadow: 0px 0px 4px 2 #000000;}
#     .NewSouvenir #EventOptionSouvenir .NewSouvenirBadge{visibility: visible; animation-name: PulseNewSouvenirBadge;
#       animation-duration: 0.6s; ...}，@keyframes PulseNewSouvenirBadge：brightness 1 → 2、translateY 1px → -1px。
#     也就是 80×80 纪念品框（#EventOptionSouvenir）右上角一个 24×24、淡金到白之间闪动的徽标。
#   dota_hud_dark_carnival_game_mode_shop.vcss_c（商店限时特惠里的纪念品，容器 56×56）：
#     .NewSouvenirBadge{horizontal-align: right; vertical-align: top; margin: 2px; width: 20px; height: 20px;
#       wash-color: #ffd84a; img-shadow: 0px 0px 3px 2 #000000;}，.NewSouvenir .NewSouvenirBadge{visibility: visible;}
#   两处的图都是 panorama/images/control_icons/24px/alert_bubble.vsvg（两个布局文件都引用它）：
#     24×24 的对话气泡（圆角矩形 1..23 × 2..19，左下角一个小尾巴到 (5, 24)），中间镂空一个「!」
#     （竖条 10.47..13.53 × 4.125..11.17，圆点圆心 (12, 14.83) 半径约 1.9）。
#   本地化 darkcarnival_tooltip_newsouvenir =「你之前尚未获得过此纪念品」。
# 检测：只看气泡实心处、而且在纪念品圆形图案（含黑边）外面的取样点（图案本身可能也是金色），
# 再看「!」镂空处是不是透出下面的暗色。实心处大部分是亮的淡金 / 白 / 黄，且「!」是暗的 → 有标记；
# 实心处几乎没有亮点 → 确定没有；介于两者之间（被鼠标说明挡住、渐显动画中）→ 不确定（None）。
NEW_BADGE = {"dialog": (80.0, 24.0, 0.0), "shop": (56.0, 20.0, 2.0)}  # (容器边长, 徽标边长, 外边距)，1080p 像素
NEW_ART_R = {"dialog": 33.0, "shop": 22.0}  # 容器中心到圆形图案外缘（含黑边）的距离：30 + 3、20 + 2
NEW_ON = 0.6  # 实心取样点里亮点占比至少这么多才算有标记
NEW_OFF = 0.1  # 不超过这么多算确定没有标记
NEW_HOLE = 0.5  # 有标记时「!」镂空处至少这么多是暗的（确认是感叹号，不是别的亮东西）


def _alert_shape(u: float, v: float) -> bool | None:
    """alert_bubble.svg（24×24 坐标）：True = 气泡实心，False = 「!」镂空，None = 气泡外面。"""
    in_rect = 1 <= u <= 23 and 2 <= v <= 19
    if in_rect:  # 四个圆角（半径 2）
        cx = 3 if u < 3 else (21 if u > 21 else None)
        cy = 4 if v < 4 else (17 if v > 17 else None)
        if cx is not None and cy is not None and (u - cx) ** 2 + (v - cy) ** 2 > 4:
            in_rect = False
    in_tail = 19 <= v <= 24 and u >= 5 and (u - 5) <= (24 - v) / 5 * 6.667
    if not (in_rect or in_tail):
        return None
    if 10.47 <= u <= 13.53 and 4.125 <= v <= 11.17:
        return False
    if (u - 12) ** 2 + (v - 14.83) ** 2 <= 1.9 ** 2:
        return False
    return True


def _alert_points() -> tuple[list, list]:
    """取样点（24×24 坐标，0.5 步长）：实心处往里收 1.3、镂空处往里收 0.5，脉冲动画上下抖 1 像素、边缘抗锯齿都不影响。"""
    solid, hole = [], []
    for i in range(48):
        for j in range(48):
            u, v = (i + 0.5) / 2, (j + 0.5) / 2
            k = _alert_shape(u, v)
            if k is None:
                continue
            e = 1.3 if k else 0.5
            if all(_alert_shape(u + du, v + dv) is k for du, dv in ((e, 0), (-e, 0), (0, e), (0, -e))):
                (solid if k else hole).append((u, v))
    return solid, hole


_ALERT_PTS = _alert_points()


def new_badge_points(box: tuple, where: str = "dialog") -> tuple[list, list]:
    """纪念品框 box（窗口坐标，含底板：对话框 80×80、商店 56×56 按实际大小）→
    (气泡实心取样点, 「!」镂空取样点)，都是窗口坐标；圆形图案里面的点不要。"""
    side, b, m = NEW_BADGE.get(where, NEW_BADGE["dialog"])
    x, y, w, h = box
    k = w / side
    bx0, by0 = x + (side - m - b) * k, y + m * k
    cx, cy = x + w / 2, y + h / 2
    r2 = ((NEW_ART_R.get(where, 33.0) + 1.0) * k) ** 2
    f = b / 24.0 * k

    def pts(src):
        out = []
        for u, v in src:
            px, py = bx0 + u * f, by0 + v * f
            if (px - cx) ** 2 + (py - cy) ** 2 > r2:
                out.append((px, py))
        return out

    return pts(_ALERT_PTS[0]), pts(_ALERT_PTS[1])


def badge_pixel(rgb) -> bool:
    """是不是「新」标记的颜色：淡金（#f7dbb3 ~ #ab9f80）、脉冲时接近白、商店里的亮黄 #ffd84a。底下的金属圆盘和按钮都很暗。"""
    r, g, b = rgb
    lum = (r + 2 * g + b) / 4
    return lum >= 150 and (r - b >= 8 or (lum >= 200 and r >= b - 12))


def new_badge(img, box: tuple, where: str = "dialog") -> bool | None:
    """纪念品图标右上角有没有「新」感叹号：True 有、False 确定没有、None 看不清（取样点不在截图里也算）。"""
    solid, hole = new_badge_points(box, where)
    if len(solid) < 8:
        return None
    hits = 0
    for x, y in solid:
        px = img.pixel(x, y)
        if px is None:
            return None
        hits += badge_pixel(px)
    frac = hits / len(solid)
    if frac <= NEW_OFF:
        return False
    if frac < NEW_ON:
        return None
    dark = [img.pixel(x, y) for x, y in hole]
    if any(p is None for p in dark):
        return None
    if dark and sum(not badge_pixel(p) for p in dark) / len(dark) < NEW_HOLE:
        return None  # 一整块都亮（比如亮色说明框挡住了）：不是感叹号
    return True


def new_badge_region(box: tuple, where: str = "dialog") -> tuple[int, int, int, int]:
    """检测「新」标记要截的那一小块（窗口坐标 x, y, 宽, 高），比徽标四周多留 2 像素。"""
    side, b, m = NEW_BADGE.get(where, NEW_BADGE["dialog"])
    x, y, w, _ = box
    k = w / side
    x0, y0 = x + (side - m - b) * k - 2, y + m * k - 2
    n = b * k + 4
    return int(x0), int(y0), int(math.ceil(n)) + 1, int(math.ceil(n)) + 1
