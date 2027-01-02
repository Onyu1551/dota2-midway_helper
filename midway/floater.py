"""游戏内悬浮图标。

屏幕边上一个可拖动的小圆标：
  - 灰圈：还没收到游戏数据；绿圈：已连上游戏；蓝圈：手动模式。
  - 有马上能合成的东西时变成绿色实心并显示数量；新出现可合成的物品时闪几下。
点一下展开精简建议面板，再点一下收起；面板里的「详情」打开完整网页。

只用 tkinter（Python 自带）。Windows 上窗口置顶、不进任务栏、点击时不抢游戏焦点。
Dota 2 用「无边框窗口」或「窗口化」都能盖在游戏上面（独占全屏不行）。没拖过圆标时，圆标停在游戏画面的右边缘，
窗口化时游戏窗口挪到哪里跟到哪里；拖过以后按保存的位置放，只在那个位置已经不在任何屏幕上时才挪回来。
"""
from __future__ import annotations

import base64
import re
import time
import tkinter as tk
import tkinter.font as tkfont

from . import config, hotkeys, itemsearch, overlay, screencap, shopscan, shuffle
from .itemstats import VAL_CLOSE, VAL_OPEN

# 配色和详情页（web/style.css）一致：黑曜石底 + 暖香槟金 + 翡翠绿 + 秘法紫 + 冰蓝
C = {
    "bg": "#0f131b", "card": "#131722", "line": "#2a3142", "edge": "#05070a", "btn": "#1a2030",
    "btn_hover": "#283149", "head": "#141925", "head_line": "#3a3322",
    "text": "#e8ecf4", "dim": "#929cb0", "ok": "#4fd198", "warn": "#e8a952", "info": "#6cb8f6",
    "aug": "#b892ff", "bad": "#eb6f66", "gold": "#e7bd5f", "note_fg": "#f4d586", "note_bg": "#2a2214",
    "badge": "#1f7a55", "badge_ring": "#7fe8bb", "ready": "#6b5217",
    "icon": "#10141e", "icon_hover": "#192030",
    "tip": "#0c0f16", "tip_line": "#4f4122", "tip_glow": "#5a4820",
    "stat": "#9be2bf", "ab": "#d6c2ff", "hint": "#6b7385",
    # 「调整」按钮按下时：暗金边框 + 亮金字；面板顶部调节区：比正文更深的次级底色，暗金细滑块
    "btn_on": "#1f1a10", "btn_on_line": "#8a6d32", "adj_bg": "#0b0e15",
    "track": "#2a2418", "track_fill": "#9c7a36", "knob": "#e7bd5f", "knob_edge": "#05070a",
}
# 下面的尺寸是「系统缩放 100%、悬浮窗大小 100%」时的逻辑像素；实际像素 = 数值 × 系统 DPI 缩放 × 悬浮窗大小，
# 圆标、面板、卡片、文字、图标、内边距和行距全部乘同一个倍率，调大调小时整体等比变化
ITEM_ICON_H = 22  # 面板里物品图标的高度
TIP_ICON_H = 44   # 数值卡片里的图标高度
TIP_W = 360
RING = {"wait": "#5a6274", "menu": "#3d8f6a", "live": "#4fd198", "manual": "#6cb8f6"}  # 圆标内层状态亮环
KEY = "#ff00fe"  # 透明色：Windows 下这个颜色的像素完全透明，圆标四角不会挡住游戏
ICON = 56  # 圆标直径
PANEL_W = 490  # 最长的英雄名（5 个字 + Lv30）+ 金钱 + 五个按钮（穿透/详情/调整/收起/退出）刚好排一行
MAX_PANEL_RATIO = 0.78  # 面板最高占屏幕工作区的比例，超出部分用滚轮滚动
# 字号（磅，系统缩放 100% 时 1 磅 = 4/3 像素）。创建字体时换算成负数字号（像素）：进程开了 Per-Monitor V2，
# Tk 的正数磅值按启动时的 DPI 换算、而且只能取整数磅，乘上 0.85、1.35 这类倍率后会和框的大小对不上；
# 负数像素字号和 px() 用同一个倍率、同一种取整，字和框一起变
FONT_PT = {"body": 11, "bold": 11, "head": 12, "num": 16, "char": 15, "tiny": 8, "tile": 7.5}
# 「商店选装」图标墙（仿 Dota 2 商店）：每格是 88×64 原版图标等比缩到 58×42，格间距 5，组标题行高 20（逻辑像素）
TILE_W, TILE_H, TILE_GAP, GRID_HEAD_H = 58, 42, 5, 20
# 「高难路线」折叠区：每套一行 [难7] 时长 + 一排小图标（88×64 等比缩到 40×29）+ 右侧「全收藏」按钮
ROUTE_W, ROUTE_H, ROUTE_GAP, ROUTE_MAX = 40, 29, 3, 3
ROUTE_DIFF = {True: ("#1b1408", "#e7bd5f"), False: ("#cfe6fb", "#1d3550")}  # 难 6+ 暖金底，难 5 冰蓝底：(字, 底)
HOT_PCT = 20  # 选取率角标：≥20% 用亮金字
TILE_LINE = {"antique": "#5e4a24", "item": "#343c4e"}  # 未收藏时的细边：古董古铜金、成品冷灰
TILE_FOOT = "#a3803c"  # 古董格子底边的古铜金细条
TILE_HOVER = {"antique": "#f4d586", "item": "#aab8d4"}
TILE_TAG_BG = "#05070a"  # 角标底色（星标、✓、选取率）
TILE_PCT_FG = "#cfe0f2"
# 图标墙顶部的搜索栏：比正文更深的输入框底色，平时冷灰细边，输入时暗金边
SEARCH_BG = "#0a0d14"
# 「神秘洗牌」独立置顶 4×6 迷你棋盘的逻辑尺寸和配色（高对比度，开箱时扫一眼就能定位红心与属性书）
SHUFFLE_CELL_W, SHUFFLE_CELL_H, SHUFFLE_GAP, SHUFFLE_PAD = 58, 46, 4, 8
SHUFFLE_STYLE = {
    "HRT": {"bg": "#3b131b", "line": "#ff5c72", "hi": "#ff8da1", "fg": "#ffdce2", "icon": "#ff5c72"},
    "TOM": {"bg": "#122645", "line": "#4da6ff", "hi": "#82c8ff", "fg": "#d8eeff", "icon": "#5eb8ff"},
    "BIG": {"bg": "#261f10", "line": "#b89038", "hi": "#dfba5c", "fg": "#f5d87e", "icon": "#f0c453"},
    "SML": {"bg": "#141925", "line": "#2e374b", "hi": "#506080", "fg": "#96a2b8", "icon": "#b0934f"},
}
SHUFFLE_DIM = {"bg": "#0f121a", "line": "#1f2533", "hi": "#30384b", "fg": "#495266", "icon": "#454c5d"}
SHUFFLE_OPENED = {"bg": "#0a0d13", "line": "#1e2736", "hi": "#34445c", "fg": "#485266", "check": "#4fd198"}
FONTS = ("Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", "SimHei")
# 标题里不含「迷乱奇境助手」，避免网页详情窗的「置顶」按钮把悬浮图标也一起改掉
WINDOW_NAME = "MidwayHelperFloat"
KEY_RGB = (0xff, 0x00, 0xfe)
FOLLOW_EVERY = 2.0  # 没拖过圆标时，多久看一次游戏窗口挪没挪


def _hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(rgb)


def font_px(pt: float, scale: float) -> int:
    """FONT_PT 里的磅数在总倍率 scale（系统 DPI 缩放 × 悬浮窗大小）下的 Tk 字号：负数 = 物理像素。"""
    return -max(1, int(round(pt * 4 / 3 * scale)))


def metrics(dpi_scale: float, user_scale: float) -> dict:
    """悬浮窗各部分在给定系统 DPI 缩放和悬浮窗大小下的实际像素尺寸。纯函数，便于测试。"""
    s = dpi_scale * user_scale

    def px(v):
        return int(round(v * s))

    return {"scale": s, "icon": px(ICON), "panel_w": px(PANEL_W), "tip_w": px(TIP_W),
            "item_icon": px(ITEM_ICON_H), "tip_icon": px(TIP_ICON_H),
            "tile_w": px(TILE_W), "tile_h": px(TILE_H), "tile_gap": max(2, px(TILE_GAP)),
            "fonts": {k: font_px(v, s) for k, v in FONT_PT.items()}}


def rescaled_position(pos, old_size: int, new_size: int, area_of, screen) -> tuple[int, int]:
    """圆标改大小后的新位置：圆心不动，再往里挪到整个圆标都在那块显示器的工作区里。
    area_of(x, y)：那个点所在显示器的工作区 (左, 上, 右, 下)，拿不到时按主屏 screen (宽, 高) 算。"""
    cx, cy = pos[0] + old_size / 2, pos[1] + old_size / 2
    x, y = int(round(cx - new_size / 2)), int(round(cy - new_size / 2))
    left, top, right, bottom = area_of(int(cx), int(cy)) or (0, 0, screen[0], screen[1])
    return int(max(left, min(x, right - new_size))), int(max(top, min(y, bottom - new_size)))


MARK_COLOR = {k: _hex(v) for k, v in shopscan.MARK_RGB.items()}  # 商店里的框：金色 = 关注的物品，青色 = 路线上还缺的
OUTLINE = _hex(shopscan.OUTLINE_RGB)
MARK_RAISE_EVERY = 1.0  # 框显示着时多久重新置顶一次（游戏窗口被激活时可能压到上面）
MARK_CHECK_DELAY = 400  # 框摆出来多少毫秒后截屏核对一次
MARK_POOL = 16  # 先建好的框窗口数；第一次显示窗口时可能抢一下焦点，所以不在游戏里临时建（多出来的框不画）
# 不用的框挪到这里。不能用 -32000：Windows 把最小化的窗口放在那个位置，Tk 会当成最小化，之后就挪不回来了
OFFSCREEN = "+-20000+-20000"
HINT_POOL = 12  # 先建好的选取率角标窗口数：商店主商品最多 4~6 件 + 限时特惠几件，或纪念品三选一（偶尔四个）
# 「只在 Dota 在前台时显示」的防抖：前台连续这么多次（每次 0.25 秒）都是别的程序才自动隐藏。
# 前台短暂变成空（Alt+Tab、Steam 通知、焦点切换的一瞬间）或者是助手自己的窗口（点了搜索框）都不算切走
HIDE_AFTER_TICKS = 4


class FrontGate:
    """判断「Dota 2 算不算在前台」的防抖器（纯逻辑，便于测试）。

    以前每 0.25 秒只看一眼前台窗口：Steam 通知、焦点短暂切换让 GetForegroundWindow 瞬间返回 0，
    或者玩家点悬浮面板搜索框（前台变成助手自己的窗口），都会被当成「切出游戏」，
    悬浮窗、商店框、角标马上隐藏、下一刻又显示，看起来就是「弹出窗口又关闭」。
    现在：前台是 Dota 或助手自己 → 马上算在前台；前台是空的 → 保持上一次的判断；
    前台是别的程序 → 连续 hide_after 次才算切走。游戏没开时不隐藏。"""

    def __init__(self, hide_after: int = HIDE_AFTER_TICKS):
        self.hide_after = max(1, int(hide_after))
        self.front = False  # 防抖后的结果：Dota（或助手自己）在前台
        self.running = False
        self.away = 0  # 连续几次前台是别的程序

    def update(self, running: bool, kind: str) -> bool:
        """喂一次 overlay.dota_focus() 的结果，返回现在该不该自动隐藏（游戏开着、但已经确定切走了）。"""
        self.running = bool(running)
        if not running:
            self.front, self.away = False, 0
            return False
        if kind in overlay.FRONT_KINDS:
            self.front, self.away = True, 0
        elif kind == "other":
            self.away += 1
            if self.away >= self.hide_after:
                self.front = False
        # kind == "none"：系统正在切焦点，保持上一次的判断
        return not self.front


def _fmt(n) -> str:
    return "?" if n is None else f"{int(n):,}"


def _num(x) -> str:
    """权重系数：12.0 → 12，0.04 → 0.04。"""
    return f"{x:g}" if isinstance(x, (int, float)) else str(x)


def _missing_text(e: dict, max_groups: int = 2) -> list[tuple]:
    """「缺 散华 2,000」「缺 护腕×2、掠夺者之斧 共 3,810」；缺得多时只写件数和总价。"""
    groups = e.get("missing_groups")
    if groups is None:
        groups = [{"name": m["name"], "cn": m["cn"], "cost": m["cost"], "count": 1} for m in e.get("missing") or []]
    if not groups:
        return []

    def label(g):
        return g["cn"] + (f"×{g['count']}" if g.get("count", 1) > 1 else "")

    if len(groups) == 1:
        g = groups[0]
        return [("  缺 ", "dim"), (f"{label(g)} {_fmt(g['cost'] * g.get('count', 1))}", "gold", g["name"])]
    if len(groups) <= max_groups:
        segs = [("  缺 ", "dim")]
        for i, g in enumerate(groups):
            if i:
                segs.append(("、", "dim"))
            segs.append((label(g), "gold", g["name"]))
        return segs + [(f" 共 {_fmt(e.get('remaining'))}", "dim")]
    return [(f"  缺 {sum(g.get('count', 1) for g in groups)} 件，共 {_fmt(e.get('remaining'))}", "dim")]


def pct_text(v) -> str:
    """选取率角标文字：≥10% 取整（41%），不到 10% 留一位小数（4.5%，整数时不写 .0）。0 或没有数据时为空。"""
    if not isinstance(v, (int, float)) or v <= 0:
        return ""
    if v >= 10:
        return f"{round(v)}%"
    return f"{v:.1f}".rstrip("0").rstrip(".") + "%"


def shop_grid(adv: dict) -> dict | None:
    """「商店选装」图标墙的数据：本英雄商店池分「专属古董」「常规成品」两组，
    组内按通关局选取率从高到低排（同分按价格从高到低，再按名字），已经拥有的古董也列出来（标 ✓）。
    没有英雄或不知道商店池时返回 None。纯函数，便于测试。"""
    hero = adv.get("hero")
    if not hero or not hero.get("known_pool"):
        return None

    def tile(p: dict, kind: str, owned: bool) -> dict:
        pct = (p.get("pick") or {}).get("win_pct") or 0
        return {"name": p["name"], "cn": p.get("cn") or p["name"], "en": p.get("en") or "",
                "price": p.get("price") or 0, "kind": kind,
                "watched": bool(p.get("watched")), "owned": owned, "pct": float(pct), "pct_text": pct_text(pct),
                "hot": pct >= HOT_PCT}

    def order(t):
        return -t["pct"], -t["price"], t["cn"]

    anti, seen = [], set()
    for p, owned in [(p, False) for p in adv.get("pool_antiques") or []] + \
                    [(p, True) for p in adv.get("pool_owned") or []]:
        if p["name"] not in seen:
            seen.add(p["name"])
            anti.append(tile(p, "antique", owned))
    items = [tile(p, "item", bool(p.get("owned"))) for p in adv.get("pool_items") or []]
    groups = [{"title": title, "kind": kind, "tiles": sorted(tiles, key=order)}
              for title, kind, tiles in (("专属古董", "antique", anti), ("常规成品", "item", items)) if tiles]
    if not groups:
        return None
    # 搜索时补在后面的「其他装备」：不在本英雄商店池、但全模式能收藏的成品和古董（advisor 的 pool_others）
    others = sorted((tile(p, "antique" if p.get("kind") == "antique" else "item", bool(p.get("owned")))
                     for p in adv.get("pool_others") or [] if p["name"] not in seen), key=order)
    watched = sum(t["watched"] for g in groups for t in g["tiles"]) + sum(t["watched"] for t in others)
    return {"groups": groups, "watched": watched, "others": others}


def grid_columns(avail: int, tile_w: int, gap: int) -> int:
    """可用宽度 avail 里每行放得下几个格子（至少 1 个）。"""
    return max(1, (int(avail) + gap) // (tile_w + gap))


def build_time(sec) -> str:
    """通关时长：2511 → 41分51秒。"""
    if not isinstance(sec, int) or sec <= 0:
        return ""
    return f"{sec // 60}分{sec % 60:02d}秒"


def route_rows(adv: dict, limit: int = ROUTE_MAX) -> list[dict]:
    """「高难路线」折叠区的数据：当前英雄前 limit 套高难通关构筑（advisor 的 builds，难度 6+ 优先）。纯函数，便于测试。"""
    if not adv.get("hero"):
        return []
    rows = []
    for b in (adv.get("builds") or [])[:limit]:
        items = [{"name": x["name"], "cn": x.get("cn") or x["name"], "watched": bool(x.get("watched")),
                  "owned": bool(x.get("owned")), "antique": bool(x.get("antique")), "known": bool(x.get("known", True))}
                 for x in b.get("items") or []]
        known = [x["name"] for x in items if x["known"]]
        rows.append({"id": b.get("id"), "diff": b.get("diff") or 0, "hi": (b.get("diff") or 0) >= 6,
                     "time": build_time(b.get("sec")), "items": items, "names": known,
                     "all_watched": bool(known) and all(x["watched"] for x in items if x["known"])})
    return rows


def puppet_line(adv: dict) -> list | None:
    """悬浮面板里「全英雄木偶王+」的一行克制提示：只在本局英雄计入、还没记过通关、成就也没完成时显示。
    GSI 不给难度，助手不会自动记，提示去详情页点一下。"""
    hero = adv.get("hero") or {}
    pk = hero.get("puppet") or {}
    heroes = (adv.get("progress") or {}).get("heroes") or {}
    if not pk.get("counted") or pk.get("done") or heroes.get("complete"):
        return None
    tail = "（这局打通了木偶王+就在详情页点「标记本局英雄」）" if pk.get("post_game") else ""
    return [("成就：木偶王+ ", "dim"), ("本局英雄未通关", "warn"),
            (f" · 已通关 {heroes.get('count', 0)}/{heroes.get('total', 0)}", "dim")] + ([(tail, "dim")] if tail else [])


def compose(adv: dict, max_craft: int = 5, max_near: int = 4, max_shop: int = 5, max_watch: int = 5) -> dict:
    """把建议数据整理成悬浮图标和面板要显示的内容。纯函数，不依赖 tkinter，便于测试。

    返回：state（图标圈颜色）、badge / badge_kind（圆标数字：能从物品栏合成的件数；没有时是配件已齐、
    等商店刷出的古董件数）、craft_names / ready_names、header、gold_text，
    以及 lines：每行是 [(文字, 样式标签) 或 (文字, 样式标签, 物品名), ...]；
    带物品名的片段会显示图标（样式为 name 时）并能悬停查看数值。
    """
    st = adv.get("status") or {}
    hero = adv.get("hero")
    gold = adv.get("gold")
    manual = st.get("mode") == "manual"
    if manual:
        state = "manual"
    elif not st.get("connected"):
        state = "wait"
    elif not hero:
        state = "menu"
    else:
        state = "live"

    def money(cost, ok):
        if ok is None or not cost:
            return []
        return [("  钱够", "ok")] if ok else [(f"  差 {_fmt(cost - (gold or 0))}", "bad")]

    def ach_tag(e):
        return [(" 成就+1", "gold")] if e.get("ach_new") else []

    settings = adv.get("settings") or {}
    keys = settings.get("hotkeys") or {}
    lines: list[list[tuple[str, str]]] = []
    if settings.get("click_through"):
        ct = keys.get("click_through") or {}
        how = "点圆标" + (f"或按 {ct['keys']} " if ct.get("ok") else "")
        lines.append([(f"鼠标穿透中：面板不响应鼠标，{how}恢复", "note")])
    lines += [[(n, "note")] for n in st.get("notes") or []]
    bad_keys = [k["keys"] for k in keys.values() if not k.get("ok")]
    if bad_keys:
        lines.append([(f"快捷键 {'、'.join(bad_keys)} 被占用，可以在 data/config.json 的 hotkeys 里换", "note")])
    watch = adv.get("watch") or []
    craft_all = [e for e in adv.get("craftable") or [] if e.get("relevant") or e.get("in_pool")]
    ready_all = [e for e in adv.get("ready") or [] if e.get("relevant") or e.get("in_pool")]
    # 关注的物品已经在「关注」里单独显示，下面几个列表不再重复（圆标数字仍然算上）
    craft = [e for e in craft_all if not e.get("watched")]
    ready = [e for e in ready_all if not e.get("watched")]
    near = [e for e in adv.get("near") or [] if not e.get("watched")]
    shop = adv.get("shopping") or []
    weights = adv.get("shop_weights") or {}

    def scroll_cost(e):
        if not e.get("scroll_total"):
            return []
        return [(f"  卷轴 {_fmt(e['scroll_total'])}", "gold")] + money(e.get("remaining"), e.get("affordable"))

    def unlikely(e):
        return [("  钱不够买缺件，商店很少刷出它", "bad")] if e.get("unlikely") else []

    if hero or manual:
        if watch:
            lines.append([("关注", "h_star")])
            for e in watch[:max_watch]:
                seg = [("★ ", "gold"), (e["cn"], "name", e["name"])] + ach_tag(e)
                if e.get("owned"):
                    seg.append(("  已拥有", "ok"))
                elif e.get("state") == "craftable":
                    seg += [("  配件齐了，能从物品栏合成", "ok")] + scroll_cost(e)
                elif e.get("state") == "ready":
                    seg += [("  配件齐了，等商店刷出", "ok")] + scroll_cost(e)
                else:
                    seg += [(f" {round((e.get('progress') or 0) * 100)}%", "dim")] + _missing_text(e) + unlikely(e)
                lines.append(seg)
            if len(watch) > max_watch:
                lines.append([(f"…还关注了 {len(watch) - max_watch} 件，点「详情」查看", "dim")])
            seen = adv.get("shop_seen") or []
            if seen:  # 商店读屏认出来、已经在游戏里画了框的
                seg = [("商店里能买：", "dim")]
                for i, m in enumerate(seen[:6]):
                    if i:
                        seg.append(("、", "dim"))
                    seg.append((m["cn"], "name", m["name"]))
                    if m.get("under"):
                        seg.append(("（限时特惠）" if m["under"] == "限时特惠" else f"（在{m['under']}下面）", "dim"))
                if len(seen) > 6:
                    seg.append((f" 等 {len(seen)} 件", "dim"))
                lines.append(seg)
        if craft:
            lines.append([("现在就能合成", "h_ok")])
            for e in craft[:max_craft]:
                seg = [("• ", "ok"), (e["cn"], "name", e["name"])] + ach_tag(e)
                seg += scroll_cost(e) or [("  直接合成", "ok")]
                steps = len(e.get("steps") or [])
                if steps > 1:
                    seg.append((f"（分 {steps} 步）", "dim"))
                if e.get("leads_to"):
                    seg.append(("  → " + "、".join(t["cn"] for t in e["leads_to"]), "dim"))
                lines.append(seg)
            if len(craft) > max_craft:
                lines.append([(f"…还有 {len(craft) - max_craft} 件，点「详情」查看", "dim")])
        if ready:
            lines.append([("配件已齐，等商店刷出", "h_ok")])
            for e in ready[:max_craft]:
                seg = [("• ", "ok"), (e["cn"], "name", e["name"])] + ach_tag(e)
                before = [s["cn"] for s in (e.get("offer_steps") or [])[:-1]]
                if before:
                    seg.append((f"  要先刷出 {'、'.join(before)}", "dim"))
                lines.append(seg + scroll_cost(e))
            if weights.get("antique_completable"):
                lines.append([(f"古董不能从物品栏合成；配件齐了以后，商店刷出它的权重 ×{_num(weights['antique_completable'])}",
                               "dim")])
        if near:
            lines.append([("差一点就能合成", "h_warn")])
            for e in near[:max_near]:
                seg = [("• ", "warn"), (e["cn"], "name", e["name"])] + ach_tag(e) + \
                      [(f" {round((e.get('progress') or 0) * 100)}%", "dim")]
                lines.append(seg + _missing_text(e) + unlikely(e))
        if shop:
            lines.append([("商店里看到就买", "h_info")])
            for s in shop[:max_shop]:
                name = s["cn"] + (f" ×{s['count']}" if (s.get("count") or 1) > 1 else "")
                seg = [("• ", "info"), (name, "name", s["name"]), (f" {_fmt(s.get('cost'))}", "gold")]
                seg += money(s.get("cost"), s.get("affordable"))
                if s.get("completes"):
                    done = [t["cn"] + ("（配件齐，等刷出）" if t.get("shop_only") else "") for t in s["completes"]]
                    seg.append(("  → " + "、".join(done), "ok"))
                    if any(t.get("ach_new") for t in s["completes"]):
                        seg.append(("（成就+1）", "gold"))
                elif s.get("targets"):
                    seg.append(("  推进 " + "、".join(dict.fromkeys(t["cn"] for t in s["targets"])), "dim"))
                lines.append(seg)
        aug = adv.get("augments") or {}
        top = [g for g in aug.get("abilities") or [] if (g.get("level") or 0) > 0][:2]
        aug_lines = []
        if top:
            aug_lines.append([("优先拿 ", "dim"), ("、".join(f"{g['cn']} Lv{g['level']}" for g in top), "aug"),
                              (" 的强化", "dim")])
        if aug.get("owned"):
            aug_lines.append([(f"背包里有 {len(aug['owned'])} 个强化还没镶嵌", "aug")])
        if aug_lines:
            lines.append([("强化", "h_aug")])
            lines += aug_lines
        opening = not (watch or craft_all or ready_all or near or shop)
        if opening:
            lines.append([("点上面「商店选装」里的图标收藏本局目标装；买到第一个组件后这里会提示合成路线。"
                           if shop_grid(adv) else "身上的物品还没凑出合成路线，买到第一个组件后这里会提示。", "dim")])
        anti = (adv.get("progress") or {}).get("antiques") or {}
        if anti and not anti.get("complete"):
            lines.append([("成就：打造古董 ", "dim"), (f"{anti.get('count', 0)}/{anti.get('target', 0)}", "gold"),
                          ("（标「成就+1」的是还没打造过的）", "dim")])
        pk = puppet_line(adv)
        if pk:
            lines.append(pk)
    elif state == "wait":
        lines.append([("收不到数据时，可以点「详情」用手动模式输入物品。", "dim")])

    if hero:
        header = (hero.get("cn") or "?") + (f" Lv{hero['level']}" if hero.get("level") else "")
    else:
        header = "手动模式" if manual else "迷乱奇境助手"
    grid = shop_grid(adv) if hero else None
    return {
        "state": state,
        "badge": len(craft_all) or len(ready_all),
        "badge_kind": "craft" if craft_all else ("ready" if ready_all else ""),
        "craft_names": [e["name"] for e in craft_all],
        "ready_names": [e["name"] for e in ready_all],
        "header": header,
        "gold_text": f"{_fmt(gold)} 金" if gold is not None else "",
        "lines": lines,
        # 商店选装图标墙；opening：刚开局（没关注、也没有能合成 / 能推进的东西），面板默认展开图标墙
        "grid": grid,
        "opening": bool(grid) and not (watch or craft_all or ready_all or near or shop),
        # 高难通关路线（默认收起的折叠区，紧跟在商店选装后面）
        "routes": route_rows(adv) if hero else [],
    }


def pick_text(p: dict | None) -> str:
    """悬停卡片里的一行选取率参考。p 是 advisor 给的 pick（metastats 的查询结果）。"""
    if not p:
        return ""
    low = "，样本少" if p.get("low_sample") else ""
    if p.get("scope") == "hero":
        who = f"该英雄 {p.get('hero_n') or 0:,} " + ("条" if "n5_pct" in p else "人次")
    else:
        who = "全英雄"
    if "n5_pct" in p:
        return f"参考选取率：难度5+ 胜利构筑 {p['n5_pct']:g}%（{who}{low}）"
    return f"参考选取率：通关局 {p['win_pct']:g}%（全对局 {p['all_pct']:g}%，{who}{low}）"

def initial_position(saved, size: int, margin: int, dota_rect, area_of, visible, screen) -> tuple[int, int]:
    """圆标的初始位置（屏幕物理像素）。
    saved：保存过的 (x, y) 或 None；dota_rect：游戏客户区 (x, y, 宽, 高) 或 None；
    area_of(x, y)：那个点所在显示器的工作区 (左, 上, 右, 下)；visible(x, y)：那个点在不在某个显示器上；screen：主屏 (宽, 高)。
    保存过且还在屏幕上：用保存的位置，只往里挪到整个圆标都在工作区里；
    没保存过：有游戏窗口时放在游戏画面右边缘、上下 30% 处（窗口化时游戏不一定在主屏、也不一定铺满屏幕），否则放在主屏右边。"""
    def clamp(x, y):
        left, top, right, bottom = area_of(x + size // 2, y + size // 2) or (0, 0, screen[0], screen[1])
        return int(max(left, min(x, right - size))), int(max(top, min(y, bottom - size)))

    if saved and visible(saved[0] + size // 2, saved[1] + size // 2):
        return clamp(*saved)
    if dota_rect and dota_rect[2] > 0 and dota_rect[3] > 0:
        dx, dy, dw, dh = dota_rect
        return clamp(dx + dw - size - margin, dy + int(dh * 0.3))
    left, top, right, bottom = area_of(screen[0] // 2, screen[1] // 2) or (0, 0, screen[0], screen[1])
    return clamp(right - size - margin, top + int((bottom - top) * 0.3))


def seen_summary(marks) -> list[dict]:
    """商店里认出来、要画框的东西，给面板显示（同一件物品在同一处只列一次）。"""
    out, keys = [], set()
    for m in marks:
        k = (m.name, m.under)
        if k not in keys:
            keys.add(k)
            out.append({"name": m.name, "cn": m.cn, "kind": m.kind, "under": m.under, "targets": list(m.targets)})
    return out


class ShopMarks:
    """在游戏商店的物品图标外面画框。每个框是一个小窗口：中间抠色透明（点在透明处直接落到游戏上）、不抢焦点，
    窗口样式和悬浮圆标完全一样（见 overlay.make_frame_window）。
    窗口一直保持显示，不用的挪到屏幕外面：反复隐藏再显示，Tk 可能会把它激活，抢走游戏的键盘焦点。"""

    def __init__(self, root, pool: int = MARK_POOL):
        self.root = root
        self.wins: list[dict] = []
        self._shown: list | None = None
        for _ in range(pool):
            self.wins.append(self._make())

    def _make(self) -> dict:
        top = tk.Toplevel(self.root)
        top.withdraw()
        top.title(WINDOW_NAME)
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        top.configure(bg=KEY)
        if overlay.IS_WIN:
            top.attributes("-transparentcolor", KEY)
        cv = tk.Canvas(top, bg=KEY, highlightthickness=0, bd=0, width=10, height=10)
        cv.pack(fill="both", expand=True)
        top.geometry("10x10" + OFFSCREEN)
        top.deiconify()
        top.update_idletasks()
        overlay.make_frame_window(overlay.root_hwnd(top), KEY_RGB)
        return {"top": top, "cv": cv, "geo": None}

    def shown(self) -> int:
        """现在摆在屏幕上的框有几个。"""
        return sum(1 for w in self.wins if w["geo"] is not None)

    def describe(self) -> str:
        """排查用：第一个摆出来的框窗口的状态，以及它在不在游戏窗口上面。"""
        w = next((w for w in self.wins if w["geo"] is not None), None)
        if w is None:
            return "没有摆出来的框"
        hwnd = overlay.root_hwnd(w["top"])
        above = overlay.z_above(hwnd, overlay.foreground_dota())
        where = {True: "在游戏窗口上面", False: "被游戏窗口压在下面", None: "游戏不在前台"}[above]
        return f"框窗口 {overlay.describe_window(hwnd)}，{where}"

    def show(self, marks) -> None:
        key = [(m.kind, tuple(int(round(v)) for v in m.rect)) for m in marks]
        if key == self._shown:
            return
        self._shown = key
        marks = list(marks)[:len(self.wins)]  # 不在游戏里临时建窗（新窗口第一次显示可能闪一下、抢焦点）
        for w, m in zip(self.wins, marks):
            self._place(w, m)
        for w in self.wins[len(marks):]:
            if w["geo"] is not None:
                w["geo"] = None
                w["top"].geometry("10x10" + OFFSCREEN)

    def clear(self) -> None:
        self.show([])

    def keep_on_top(self) -> None:
        for w in self.wins:
            if w["geo"] is not None:
                overlay.keep_topmost(overlay.root_hwnd(w["top"]))

    def _place(self, w: dict, m) -> None:
        # 大小、线宽、和图标之间的缝都按图标大小算（shopscan.frame_geometry）：贴近图标外缘，
        # 不挡商品上方的锁定按钮，两边各描 1 像素深色边；金框（关注的物品）比青框粗 1 像素
        X, Y, W, H, t, o = shopscan.frame_geometry(m.rect, m.kind)
        geo = (W, H, X, Y)
        color = MARK_COLOR.get(m.kind, C["info"])
        if w["geo"] == (geo, color):
            return
        top, cv = w["top"], w["cv"]
        cv.configure(width=W, height=H)
        cv.delete("all")
        # 由外向里：深色描边、彩色框线、深色描边，再往里是抠掉的透明色（包括框和图标之间的缝）
        for inset, fill in ((0, OUTLINE), (o, color), (o + t, OUTLINE), (2 * o + t, KEY)):
            cv.create_rectangle(inset, inset, W - inset, H - inset, fill=fill, outline="")
        top.geometry(f"{W}x{H}+{X}+{Y}")
        # 先让 Tk 把新位置真正应用到窗口上，再调整层级：在这之前调 SetWindowPos，Tk 会收到旧位置的通知，
        # 把还没应用的新位置覆盖掉，框就留在屏幕外了
        top.update_idletasks()
        w["geo"] = (geo, color)
        overlay.keep_topmost(overlay.root_hwnd(top))


class SouvenirBadges:
    """选纪念品时摆在每个候选纪念品正上方、买装备时摆在商店主商品和限时特惠装备正上方的选取率角标（同一个窗口池）。每个角标是一个小窗口，窗口样式和悬浮圆标完全一样
    （置顶、不抢焦点、不进任务栏，见 overlay.make_overlay_window；不加整窗穿透、不排除截屏，免得 4K 无边框下看不见）。
    窗口先建好放在池子里，平时挪到屏幕外面：在游戏里临时建窗、反复隐藏再显示，Tk 可能会把它激活，抢走键盘焦点。
    角标只摆在图标外面（上方，放不下时下方），不挡图标、不挡点卡片，也不会被下一帧截进比对的区域。"""

    def __init__(self, root, family: str, pool: int = HINT_POOL):
        self.root = root
        self.family = family
        self._fonts: dict[int, tkfont.Font] = {}
        self.wins: list[dict] = [self._make() for _ in range(pool)]
        self._shown: list | None = None
        self.placed: list[tuple] = []  # 摆出来的 (X, Y, 宽, 高, 样式)，截屏核对用

    def _make(self) -> dict:
        top = tk.Toplevel(self.root)
        top.withdraw()
        top.title(WINDOW_NAME)
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        top.configure(bg=C["bg"])
        cv = tk.Canvas(top, bg=C["bg"], highlightthickness=0, bd=0, width=10, height=10)
        cv.pack(fill="both", expand=True)
        top.geometry("10x10" + OFFSCREEN)
        top.deiconify()
        top.update_idletasks()
        overlay.make_overlay_window(top)
        return {"top": top, "cv": cv, "geo": None}

    def font(self, px: int) -> tkfont.Font:
        if px not in self._fonts:  # 负数字号 = 像素（进程按显示器 DPI 感知，像素就是物理像素）
            self._fonts[px] = tkfont.Font(root=self.root, family=self.family, size=-px, weight="bold")
        return self._fonts[px]

    def layout(self, h, clip) -> tuple:
        """角标的 (X, Y, 宽, 高, 文字, 样式, 字号)：字号跟着图标大小走，宽高按文字量出来。"""
        px = shopscan.hint_font_px(h.rect[3])
        f = self.font(px)
        text = shopscan.hint_text(h)
        padx, pady = max(6, round(px * 0.6)), max(3, round(px * 0.25))  # 左右留白饱满一点，含护边和色框
        bw = f.measure(text) + 2 * padx
        bh = f.metrics("linespace") + 2 * pady
        X, Y, _ = shopscan.hint_geometry(h.rect, bw, bh, clip, h.frame, h.avoid)
        return X, Y, bw, bh, text, shopscan.hint_style(h), px

    def shown(self) -> int:
        return sum(1 for w in self.wins if w["geo"] is not None)

    def describe(self) -> str:
        w = next((w for w in self.wins if w["geo"] is not None), None)
        if w is None:
            return "没有摆出来的角标"
        hwnd = overlay.root_hwnd(w["top"])
        above = overlay.z_above(hwnd, overlay.foreground_dota())
        where = {True: "在游戏窗口上面", False: "被游戏窗口压在下面", None: "游戏不在前台"}[above]
        return f"角标窗口 {overlay.describe_window(hwnd)}，{where}"

    def show(self, hints, clip=None) -> None:
        key = [(h.name, h.top, h.pct, h.approx, h.basis, h.frame, h.is_new, h.ach, tuple(int(round(v)) for v in h.rect))
               for h in hints] + [clip]
        if key == self._shown:
            return
        self._shown = key
        hints = list(hints)[:len(self.wins)]  # 不在游戏里临时建窗（同 ShopMarks.show）
        self.placed = [self._place(w, h, clip) for w, h in zip(self.wins, hints)]
        for w in self.wins[len(hints):]:
            if w["geo"] is not None:
                w["geo"] = None
                w["top"].geometry("10x10" + OFFSCREEN)

    def clear(self) -> None:
        self.show([])

    def keep_on_top(self) -> None:
        for w in self.wins:
            if w["geo"] is not None:
                overlay.keep_topmost(overlay.root_hwnd(w["top"]))

    def _place(self, w: dict, h, clip) -> tuple:
        X, Y, bw, bh, text, style, px = self.layout(h, clip)
        geo = (X, Y, bw, bh, text, style)
        if w["geo"] != geo:
            top, cv = w["top"], w["cv"]
            # 双层描边铭牌：1 像素深黑护边 → 内层色框（最高的金色、粗一点）→ 底色 → 居中文字
            g = 1
            t = max(1, round(px / 10)) + (1 if style in ("top", "new") else 0)  # 最高的和「新!」框线粗一点
            cv.configure(width=bw, height=bh)
            cv.delete("all")
            cv.create_rectangle(0, 0, bw, bh, fill=shopscan.HINT_GUARD, outline="")
            cv.create_rectangle(g, g, bw - g, bh - g, fill=_hex(shopscan.HINT_RGB[style]), outline="")
            cv.create_rectangle(g + t, g + t, bw - g - t, bh - g - t, fill=shopscan.HINT_BG[style], outline="")
            cv.create_text(bw / 2, bh / 2, text=text, fill=shopscan.HINT_FG[style], font=self.font(px))
            top.geometry(f"{bw}x{bh}+{X}+{Y}")
            top.update_idletasks()  # 先让新位置生效再调层级（同 ShopMarks._place）
            w["geo"] = geo
            overlay.keep_topmost(overlay.root_hwnd(top))
        return X, Y, bw, bh, style


class GoldSlider:
    """面板调节区里的暗金细滑块（tk.Canvas 自绘）：暗金轨道、已选部分亮一点、亮金圆形滑钮。
    点击轨道跳到那个位置，按住拖动连续调；值按 step 取整，变了才调 on_change(新值)。
    拖动时按「按下那一刻」画布的屏幕位置和宽度换算：调大小会让面板和滑块一起变宽、挪位置，
    按实时位置算会来回跳。"""

    def __init__(self, master, lo: float, hi: float, step: float, value: float, on_change, bg: str):
        self.lo, self.hi, self.step = lo, hi, step
        self.value = value
        self.on_change = on_change
        self.h, self.r, self.track = 20, 6, 3
        self._grab: tuple[int, int] | None = None
        cv = self.cv = tk.Canvas(master, bg=bg, highlightthickness=0, bd=0, cursor="hand2", height=self.h, width=60)
        cv.bind("<ButtonPress-1>", self._press)
        cv.bind("<B1-Motion>", self._motion)
        cv.bind("<ButtonRelease-1>", self._release)
        cv.bind("<Configure>", lambda e: self.draw())

    def resize(self, h: int, r: int, track: int):
        self.h, self.r, self.track = h, r, track
        self.cv.configure(height=h, width=max(40, 5 * h))
        self.draw()

    def snap(self, v: float) -> float:
        v = max(self.lo, min(v, self.hi))
        return round(self.lo + round((v - self.lo) / self.step) * self.step, 2)

    def _span(self, w: int) -> tuple[float, float]:
        pad = self.r + 1
        return pad, max(pad + 1, w - pad)

    def value_at(self, x: float, width: int) -> float:
        """画布里横坐标 x（宽 width 时）对应的值。"""
        x0, x1 = self._span(width)
        frac = max(0.0, min((x - x0) / (x1 - x0), 1.0))
        return self.snap(self.lo + frac * (self.hi - self.lo))

    def set(self, v: float):
        if v != self.value:
            self.value = v
            self.draw()

    def draw(self):
        cv = self.cv
        w = cv.winfo_width()
        if w <= 1:
            w = int(cv.cget("width"))
        cy = self.h / 2
        x0, x1 = self._span(w)
        xv = x0 + (x1 - x0) * (self.value - self.lo) / (self.hi - self.lo)
        cv.delete("all")
        cv.create_line(x0, cy, x1, cy, fill=C["track"], width=self.track, capstyle="round")
        cv.create_line(x0, cy, xv, cy, fill=C["track_fill"], width=self.track, capstyle="round")
        r = self.r
        cv.create_oval(xv - r, cy - r, xv + r, cy + r, fill=C["knob"], outline=C["knob_edge"], width=1)
        hi = max(1, r // 3)  # 滑钮上的一点高光，和详情页滑块的径向渐变呼应
        cv.create_oval(xv - hi, cy - r * 0.55 - hi / 2, xv + hi, cy - r * 0.55 + hi * 1.5, fill="#fff3cc", outline="")

    def _drag_to(self, x_root: int):
        rootx, width = self._grab or (self.cv.winfo_rootx(), self.cv.winfo_width())
        v = self.value_at(x_root - rootx, width)
        if v != self.value:
            self.value = v
            self.draw()
            self.on_change(v)

    def _press(self, e):
        self._grab = (self.cv.winfo_rootx(), self.cv.winfo_width())
        self._drag_to(e.x_root)
        return "break"

    def _motion(self, e):
        if self._grab:
            self._drag_to(e.x_root)
        return "break"

    def _release(self, e):
        if self._grab:
            self._drag_to(e.x_root)
        self._grab = None
        self.draw()
        return "break"


class ShuffleBoard:
    """「神秘洗牌」独立置顶 4×6 迷你棋盘浮窗。

    窗口在 Floater 初始化时预先建好、默认隐藏（不在游戏里临时新建 Toplevel，不抢焦点、不进任务栏），
    不随开箱时英雄移动而漂移；拖动标题栏可挪到屏幕任意位置并记住坐标。
    功能：
      - 清晰区分 4 类奖励：♥红心 / 蓝书属性书 / 500 大金币 / 150 小金币（全部自绘矢量+BMP字符，兼容 Tk 8.6）；
      - 一键「只看重点」高亮红心 + 属性书、压暗金币；
      - 左键点击任意格标记 / 取消「已开箱」，实时显示 已开 N/3 与剩余奖励计数；
      - 随悬浮窗的缩放倍率、不透明度和「切出游戏隐藏 / 快捷键隐藏」同步。
    """

    def __init__(self, fl: Floater):
        self.fl = fl
        self.board: tuple[str, ...] | None = None
        self.partial = False
        self.opened: set[int] = set()
        self.focus_high = False
        self.open = False
        self.hwnd: int | None = None
        self._pos: tuple[int, int] | None = None
        self._drag: list | None = None
        self._hover: int | None = None
        self._cells: list[dict] = []
        self._build()

    def _build(self):
        fl = self.fl
        top = self.top = tk.Toplevel(fl.root)
        top.withdraw()
        top.title(WINDOW_NAME)
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        top.configure(bg=C["edge"])
        frame = tk.Frame(top, bg=C["tip_line"])
        frame.pack(fill="both", expand=True, padx=1, pady=1)
        inner = tk.Frame(frame, bg=C["bg"])
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        bar = self.bar = tk.Frame(inner, bg=C["head"], cursor="fleur")
        bar.pack(fill="x")
        tk.Frame(inner, bg=C["head_line"], height=1).pack(fill="x")
        head = self.head = tk.Frame(bar, bg=C["head"], cursor="fleur")
        head.pack(fill="x")
        self.l_title = tk.Label(head, text="神秘洗牌 4×6", font=fl.f_bold, fg=C["note_fg"], bg=C["head"], anchor="w")
        self.l_count = tk.Label(head, text="已开 0/3", font=fl.f_tiny, fg=C["dim"], bg=C["head"])
        self.b_close = fl._make_btn(head, "×", self.close)
        self.b_reset = fl._make_btn(head, "重置", self.reset_opened)
        self.b_focus = fl._make_btn(head, "只看重点", self.toggle_focus)
        for b in (self.b_close, self.b_reset, self.b_focus):
            b.pack(side="right")
        self.l_title.pack(side="left")
        self.l_count.pack(side="left")
        for w in (bar, head, self.l_title, self.l_count):
            w.bind("<ButtonPress-1>", self._press)
            w.bind("<B1-Motion>", self._motion)
            w.bind("<ButtonRelease-1>", self._release)

        self.cv = tk.Canvas(inner, bg=C["bg"], highlightthickness=0, bd=0, cursor="hand2", takefocus=0)
        self.cv.pack(fill="both", expand=True)
        self.cv.bind("<Motion>", self._on_motion)
        self.cv.bind("<Leave>", self._on_leave)
        self.cv.bind("<ButtonRelease-1>", self._on_click)
        self.cv.bind("<ButtonRelease-3>", self._on_click)

        foot = self.foot = tk.Frame(inner, bg=C["adj_bg"])
        foot.pack(fill="x")
        self.l_foot = tk.Label(foot, text="", font=fl.f_tiny, fg=C["dim"], bg=C["adj_bg"], anchor="w")
        self.l_foot.pack(fill="x")

        for w in (bar, head, self.l_title, self.l_count, self.b_close, self.b_reset, self.b_focus,
                  self.cv, foot, self.l_foot):
            w.bind("<Control-MouseWheel>", fl._wheel_scale)

        self._layout()
        # 同 _build_tip：先在屏幕外初始化一次 HWND 和置顶样式，之后平时 withdraw
        top.geometry("200x160+-32000+-32000")
        top.deiconify()
        top.update_idletasks()
        self.hwnd = overlay.make_overlay_window(top)
        self.apply_opacity()
        top.withdraw()

    def _grid_size(self) -> tuple[int, int]:
        px = self.fl.px
        cw, ch = px(SHUFFLE_CELL_W), px(SHUFFLE_CELL_H)
        gap, pad = max(2, px(SHUFFLE_GAP)), px(SHUFFLE_PAD)
        w = pad * 2 + shuffle.COLS * cw + (shuffle.COLS - 1) * gap
        h = pad * 2 + shuffle.ROWS * ch + (shuffle.ROWS - 1) * gap
        return w, h

    def _layout(self):
        px = self.fl.px
        self.head.pack_configure(padx=px(8), pady=px(5))
        self.l_count.pack_configure(padx=(px(6), 0))
        for b in (self.b_close, self.b_reset, self.b_focus):
            b.configure(padx=px(5), pady=px(1))
            b.pack_configure(padx=(px(3), 0))
        self.l_foot.pack_configure(padx=px(8), pady=px(4))
        gw, gh = self._grid_size()
        self.cv.configure(width=gw, height=gh)

    def _window_size(self) -> tuple[int, int]:
        gw, gh = self._grid_size()
        self.top.update_idletasks()
        head_h = max(self.fl.px(26), self.bar.winfo_reqheight() + 1)
        foot_h = max(self.fl.px(20), self.foot.winfo_reqheight())
        return gw + 4, head_h + gh + foot_h + 4

    def _default_pos(self, w: int, h: int) -> tuple[int, int]:
        fl = self.fl
        f = fl.cfg.get("floater") or {}
        sx, sy = f.get("shuffle_x"), f.get("shuffle_y")
        if isinstance(sx, int) and isinstance(sy, int) and overlay.point_visible(sx + w // 2, sy + h // 2):
            return self._clamp(sx, sy, w, h)
        rect = fl._dota_rect()
        margin = fl.px(18)
        if rect and rect[2] > 0 and rect[3] > 0:
            dx, dy, dw, dh = rect
            # 停在游戏画面右上角，完全避开中央 4×6 场地、左侧计分板与底部技能栏
            return self._clamp(dx + dw - w - margin, dy + max(fl.px(64), int(dh * 0.08)), w, h)
        left, top, right, bottom = fl._area()
        return self._clamp(right - w - margin, top + fl.px(64), w, h)

    def _clamp(self, x: int, y: int, w: int, h: int) -> tuple[int, int]:
        screen = (self.fl.root.winfo_screenwidth(), self.fl.root.winfo_screenheight())
        left, top, right, bottom = overlay.work_area(x + w // 2, y + h // 2) or (0, 0, screen[0], screen[1])
        return int(max(left, min(x, right - w))), int(max(top, min(y, bottom - h)))

    def set_board(self, board, partial: bool = False, show: bool = True) -> None:
        if not board or len(board) != shuffle.CELLS:
            return
        self.board = tuple(board)
        self.partial = bool(partial)
        self.opened.clear()
        self._hover = None
        self.redraw()
        if show:
            self.show()

    def show(self) -> None:
        if self.board is None:
            return
        self.open = True
        self.redraw()
        if self.fl._visible():
            self._present()

    def close(self) -> None:
        self.open = False
        self._hover = None
        self.top.withdraw()
        self.fl._sync_shuffle_bar()

    def toggle(self) -> None:
        if self.open:
            self.close()
        elif self.board is not None:
            self.show()

    def _present(self) -> None:
        w, h = self._window_size()
        if self._pos is None:
            self._pos = self._default_pos(w, h)
        else:
            self._pos = self._clamp(self._pos[0], self._pos[1], w, h)
        x, y = self._pos
        self.top.geometry(f"{w}x{h}+{x}+{y}")
        if not self.top.winfo_viewable():
            self.top.update_idletasks()
            self.top.deiconify()
            self.top.update_idletasks()
            self.hwnd = overlay.make_overlay_window(self.top)
            self.apply_opacity()
        else:
            self.keep_on_top()
        self.fl._sync_shuffle_bar()

    def apply_visibility(self) -> None:
        if not self.open or self.board is None:
            return
        if self.fl._visible():
            self._present()
        else:
            self.top.withdraw()

    def apply_scale(self) -> None:
        self._layout()
        if self.board is not None:
            self.redraw()
        if self.open and self.fl._visible():
            self._present()

    def apply_opacity(self) -> None:
        if overlay.IS_WIN:
            overlay.set_opacity(self.hwnd, self.fl.opacity)
            return
        try:
            self.top.attributes("-alpha", self.fl.opacity)
        except tk.TclError:
            pass

    def keep_on_top(self) -> None:
        if self.open and self.fl._visible() and self.hwnd:
            overlay.keep_topmost(self.hwnd)

    def toggle_focus(self, on: bool | None = None) -> None:
        self.focus_high = (not self.focus_high) if on is None else bool(on)
        if self.focus_high:
            self.fl._btn_on.add(self.b_focus)
        else:
            self.fl._btn_on.discard(self.b_focus)
        self.fl._style_btn(self.b_focus)
        if self.board is not None:
            self.redraw()

    def toggle_opened(self, idx: int) -> None:
        if self.board is None or not (0 <= idx < shuffle.CELLS):
            return
        if idx in self.opened:
            self.opened.remove(idx)
        else:
            self.opened.add(idx)
        self.redraw()

    def reset_opened(self) -> None:
        if self.opened:
            self.opened.clear()
            self.redraw()

    def redraw(self) -> None:
        if self.board is None:
            return
        fl = self.fl
        px = fl.px
        cv = self.cv
        cw, ch = px(SHUFFLE_CELL_W), px(SHUFFLE_CELL_H)
        gap, pad = max(2, px(SHUFFLE_GAP)), px(SHUFFLE_PAD)
        gw, gh = self._grid_size()
        cv.configure(width=gw, height=gh)
        cv.delete("all")
        cells: list[dict] = []

        for idx, kind in enumerate(self.board):
            r, c = divmod(idx, shuffle.COLS)
            x0 = pad + c * (cw + gap)
            y0 = pad + r * (ch + gap)
            x1, y1 = x0 + cw, y0 + ch
            opened = idx in self.opened
            high = kind in shuffle.HIGH_VALUE
            dimmed = self.focus_high and not high

            if opened:
                st = SHUFFLE_OPENED
                bw = max(1, px(1))
            elif dimmed:
                st = SHUFFLE_DIM
                bw = max(1, px(1))
            else:
                st = SHUFFLE_STYLE.get(kind, SHUFFLE_STYLE["SML"])
                bw = max(2, px(2.2 if (self.focus_high and high) else (1.8 if high else 1.1)))

            o = bw / 2.0
            cv.create_rectangle(x0, y0, x1, y1, fill=st["bg"], outline="")
            border = cv.create_rectangle(x0 + o, y0 + o, x1 - o, y1 - o, outline=st["line"], width=bw)

            cx = (x0 + x1) / 2.0
            iy = y0 + ch * 0.36
            ty = y0 + ch * 0.74
            icon_col = st["fg"] if opened else st["icon"]
            fg = st["fg"]

            if kind == "HRT":
                cv.create_text(cx, iy, text="♥", fill=icon_col, font=fl.f_head)
                label = "红心"
            elif kind == "TOM":
                # 自绘属性书小图标（深蓝书封 + 金饰条 + 浅色书页，避免补充平面 emoji 在 Tk 8.6 报错）
                bw_i, bh_i = px(13), px(12)
                bx0, by0 = cx - bw_i / 2.0, iy - bh_i / 2.0
                cv.create_rectangle(bx0, by0, bx0 + bw_i, by0 + bh_i, fill=icon_col, outline=fg, width=1)
                cv.create_line(bx0 + bw_i * 0.25, by0 + 1, bx0 + bw_i * 0.25, by0 + bh_i - 1,
                               fill="#0e1b30" if not opened else st["bg"], width=max(1, px(1.2)))
                cv.create_line(bx0 + bw_i * 0.45, by0 + bh_i * 0.42, bx0 + bw_i * 0.85, by0 + bh_i * 0.42,
                               fill="#ffe28a" if not opened else fg, width=max(1, px(1.2)))
                label = "属性书"
            elif kind == "BIG":
                rad = max(4, px(6.5))
                cv.create_oval(cx - rad, iy - rad, cx + rad, iy + rad, fill=icon_col,
                               outline="#fff0b3" if not (opened or dimmed) else st["line"], width=1)
                label = "500"
            else:
                rad = max(3, px(4.0))
                cv.create_oval(cx - rad, iy - rad, cx + rad, iy + rad, fill=icon_col, outline="")
                label = "150"

            cv.create_text(cx, ty, text=label, fill=fg, font=fl.f_bold if (high and not opened) else fl.f_tile)

            if opened:
                cv.create_line(x0 + px(5), y1 - px(5), x1 - px(5), y0 + px(5), fill=st["line"], width=max(1, px(1.2)))
                cv.create_text(x1 - px(4), y0 + px(2), text="✓", anchor="ne", fill=st["check"], font=fl.f_tile)

            cells.append({"idx": idx, "rect": (x0, y0, x1, y1), "border": border,
                          "line": st["line"], "hi": st["hi"]})
        self._cells = cells
        self._hover = None

        n_open = len(self.opened)
        if n_open >= shuffle.OPEN_TRIES:
            self.l_count.configure(text=f"已开满 {n_open}/{shuffle.OPEN_TRIES} ✓", fg=C["ok"])
        else:
            self.l_count.configure(text=f"已开 {n_open}/{shuffle.OPEN_TRIES}", fg=C["gold"] if n_open else C["dim"])

        rem = {"HRT": 0, "TOM": 0, "BIG": 0, "SML": 0}
        for i, k in enumerate(self.board):
            if i not in self.opened and k in rem:
                rem[k] += 1
        foot = f"剩 ♥{rem['HRT']} · 属性书{rem['TOM']} · 500×{rem['BIG']} · 150×{rem['SML']}"
        if self.partial:
            foot += " · 仅追踪部分轮次"
        elif n_open >= shuffle.OPEN_TRIES:
            foot += " · 点 × 关闭"
        else:
            foot += " · 左键标已开"
        self.l_foot.configure(text=foot, fg=C["warn"] if self.partial else C["dim"])

    def _hit(self, x: float, y: float) -> int | None:
        for c in self._cells:
            x0, y0, x1, y1 = c["rect"]
            if x0 <= x < x1 and y0 <= y < y1:
                return c["idx"]
        return None

    def _set_hover(self, idx: int | None) -> None:
        if idx == self._hover:
            return
        for j, bright in ((self._hover, False), (idx, True)):
            if j is not None and j < len(self._cells):
                c = self._cells[j]
                self.cv.itemconfigure(c["border"], outline=c["hi"] if bright else c["line"])
        self._hover = idx

    def _on_motion(self, e):
        self._set_hover(self._hit(e.x, e.y))

    def _on_leave(self, _e=None):
        self._set_hover(None)

    def _on_click(self, e):
        idx = self._hit(e.x, e.y)
        if idx is not None:
            self.toggle_opened(idx)
        return "break"

    def _press(self, e):
        if self._pos is None:
            w, h = self._window_size()
            self._pos = self._default_pos(w, h)
        self._drag = [e.x_root, e.y_root, self._pos[0], self._pos[1], False]

    def _motion(self, e):
        d = self._drag
        if not d:
            return
        dx, dy = e.x_root - d[0], e.y_root - d[1]
        if not d[4] and abs(dx) + abs(dy) < self.fl.px(4):
            return
        d[4] = True
        w, h = self._window_size()
        self._pos = self._clamp(d[2] + dx, d[3] + dy, w, h)
        self.top.geometry(f"+{self._pos[0]}+{self._pos[1]}")

    def _release(self, _e):
        d, self._drag = self._drag, None
        if d and d[4] and self._pos is not None:
            self.fl._save(shuffle_x=self._pos[0], shuffle_y=self._pos[1])


class Floater:
    def __init__(self, app, open_details, cfg: dict, save_cfg=None, log=print, use_hotkeys: bool = True):
        overlay.set_dpi_aware()
        self.app = app
        self.open_details = open_details
        self.cfg = cfg
        self.save_cfg = save_cfg or (lambda c: None)
        self.log = log
        self._hidden_user = False  # 快捷键隐藏
        self._hover = False  # 鼠标在圆标上：底色轻微提亮
        self._hidden_auto = False  # 「只在 Dota 在前台时显示」时，切出游戏自动隐藏
        self._front = FrontGate()  # 前台判断防抖：焦点短暂抖动不隐藏悬浮窗、不撤商店框和角标
        self._dota_hwnd = None  # 最近一次在前台的 Dota 窗口（焦点短暂离开时，商店框按它核对窗口位置）
        self._shown_now: bool | None = None  # 圆标现在是显示（True）还是隐藏（False）；None = 还没按可见性设置过
        self._click_through = bool((cfg.get("floater") or {}).get("click_through"))
        f0 = cfg.get("floater") or {}
        # 没拖过圆标（没保存位置）时，圆标跟着游戏窗口放；拖过一次以后就按保存的位置
        self._follow = not (isinstance(f0.get("x"), int) and isinstance(f0.get("y"), int))
        self._followed_rect = None
        self._last_follow = 0.0
        self._hero_npc = None
        self.root = tk.Tk(className=WINDOW_NAME)
        self.root.withdraw()
        self.root.title(WINDOW_NAME)
        # 系统 DPI 缩放（Per-Monitor V2 下 Tk 按启动时主屏的 DPI 算：100% → 1.0，150% → 1.5），
        # 再乘玩家在「悬浮窗设置」里调的悬浮窗大小
        self.dpi_scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self.user_scale = config.float_scale(f0)
        self.scale = self.dpi_scale * self.user_scale
        # 不透明度：悬浮面板、数值卡片和圆标一起用；商店框和选取率角标不受影响
        self.opacity = config.float_opacity(f0)
        self.adjust_open = False  # 面板顶部「调整」调节区展开了没有
        self.panel_open = False
        self.icon_hwnd = self.panel_hwnd = None
        self._stop = False
        self._drag = None
        self._view: dict | None = None
        self._seen = None
        self._last_refresh = 0.0
        self._last_top = 0.0
        self._prev_craft: set | None = None
        self._flash_left = 0
        self._panel_h = self.px(160)
        self._err_logged = False
        self.icons = getattr(app, "icons", None)
        self._images: dict[tuple[str, int], tk.PhotoImage | None] = {}
        self._tip_item: str | None = None
        self._tip_hide_job = None
        self._tip_h = self.px(120)
        self._tip_y = 0  # 卡片上次对齐的鼠标所在行（屏幕坐标），重新量高度后按它重新摆放
        self.tip_hwnd = None
        # 「商店选装」图标墙：_grid_user 是玩家手动点折叠头选的展开 / 收起（None = 按开局规则自动），换英雄时清掉
        self._grid_user: bool | None = None
        self._grid_hero = None
        self.grid_cv: tk.Canvas | None = None
        self._grid_tiles: list[dict] = []
        self._grid_hover: int | None = None
        # 图标墙顶部的搜索栏：grid_box（搜索栏 + 图标画布）嵌在文字区里，刷新面板时原地保留，不重建输入框，
        # 输入中文时不会打断输入法选词、也不丢光标。_search_active：玩家点了搜索框、面板临时允许获得键盘焦点
        self.grid_box: tk.Frame | None = None
        self.search_entry: tk.Entry | None = None
        self._search_var = tk.StringVar(master=self.root, value="")
        self._search_var.trace_add("write", self._on_search_write)
        self._search_job = None
        self._search_active = False
        self._search_since = 0.0
        self._search_prev_fg = None
        self._grid_shown: dict | None = None
        self._search_scale = None
        # 「高难路线」折叠区（默认收起）：展开时嵌一块画布，每次重画面板都重建（里面没有输入框）
        self._routes_open = False
        self.route_cv: tk.Canvas | None = None
        self._route_hits: list[dict] = []
        self._route_hover: int | None = None
        self._init_fonts()
        self._build_icon()
        self._build_panel()
        self._build_tip()
        # 商店读屏（app.shop_watch 由 run.py 设置）：给关注的物品和缺的配件在游戏商店里画框
        self.shop = getattr(app, "shop_watch", None)
        self.marks = ShopMarks(self.root) if self.shop is not None else None
        # 同一个读屏线程还认纪念品选项：在每个候选纪念品上方摆难度 5+ 选取率角标
        self.badges = SouvenirBadges(self.root, self.font_family) if self.shop is not None else None
        self._marks_state = None
        self._marks_raised = 0.0
        self._marks_checked: tuple | None = None
        self._hints_checked: tuple | None = None
        # 神秘洗牌纯视觉追踪（app.shuffle_watch 由 run.py 设置）与独立置顶 4×6 迷你棋盘
        self.shuffle = getattr(app, "shuffle_watch", None)
        self._shuffle_seq = -1
        self._shuffle_auto_shown: bool | None = None
        self._shuffle_board_seq = 0
        self._shuffle_snap: shuffle.ShuffleSnapshot | None = None
        self.shuffle_board = ShuffleBoard(self)
        self._sync_shuffle_bar()
        self.hk = hotkeys.Hotkeys(cfg.get("hotkeys"), log=log) if use_hotkeys else None
        if self.hk and hasattr(app, "hotkeys"):
            app.hotkeys = self.hk.status

    def px(self, v: float) -> int:
        return int(round(v * self.scale))

    # ---------------------------------------------------------------- 构建窗口
    def _init_fonts(self):
        fams = set(tkfont.families(self.root))
        fam = next((f for f in FONTS if f in fams), "TkDefaultFont")
        self.font_family = fam

        def mk(key, weight="normal"):
            return tkfont.Font(root=self.root, family=fam, size=font_px(FONT_PT[key], self.scale), weight=weight)

        self._fonts = {"body": mk("body"), "bold": mk("bold", "bold"), "head": mk("head", "bold"),
                       "num": mk("num", "bold"), "char": mk("char", "bold"), "tiny": mk("tiny"),
                       "tile": mk("tile", "bold")}
        self.f_body, self.f_bold, self.f_head = self._fonts["body"], self._fonts["bold"], self._fonts["head"]
        self.f_num, self.f_char, self.f_tiny = self._fonts["num"], self._fonts["char"], self._fonts["tiny"]
        self.f_tile = self._fonts["tile"]

    def _apply_fonts(self):
        """按当前倍率改字号。Tk 的命名字体改了以后，所有用它的控件、标签样式和画布文字自动跟着变。"""
        for key, f in self._fonts.items():
            f.configure(size=font_px(FONT_PT[key], self.scale))

    def _build_icon(self):
        r = self.root
        r.overrideredirect(True)
        r.attributes("-topmost", True)
        size = self.px(ICON)
        bg = KEY if overlay.IS_WIN else C["bg"]
        r.configure(bg=bg)
        if overlay.IS_WIN:
            r.attributes("-transparentcolor", KEY)
        cv = self.cv = tk.Canvas(r, width=size, height=size, bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        cv.pack()
        # 双环徽章：外层极暗护边（亮背景上不吃色）+ 内层状态亮环，中间深黑曜石底。坐标在 _layout_icon 里按倍率算
        self._guard = cv.create_oval(0, 0, 1, 1, fill=C["edge"], outline="")
        self._oval = cv.create_oval(0, 0, 1, 1, fill=C["icon"], outline=RING["wait"])
        self._t_main = cv.create_text(0, 0, text="迷", fill=C["dim"], font=self.f_char)
        self._t_sub = cv.create_text(0, 0, text="", fill=C["text"], font=self.f_tiny)
        self._layout_icon()
        cv.bind("<ButtonPress-1>", self._press)
        cv.bind("<B1-Motion>", self._motion)
        cv.bind("<ButtonRelease-1>", lambda e: self._release(e, click_toggles=True))
        cv.bind("<ButtonRelease-3>", lambda e: self.toggle())
        cv.bind("<Enter>", lambda e: self._set_hover(True))
        cv.bind("<Leave>", lambda e: self._set_hover(False))
        cv.bind("<Control-MouseWheel>", self._wheel_scale)
        x, y = self._initial_pos(size)
        # 图标位置以这里记录的为准：geometry() 改位置后 winfo_x() 要等窗口系统处理完才会更新
        self._pos = (x, y)
        r.geometry(f"{size}x{size}+{x}+{y}")
        r.deiconify()
        r.update_idletasks()
        self.icon_hwnd = overlay.make_overlay_window(r)
        self._shown_now = True
        self._apply_opacity()

    def _layout_icon(self):
        """圆标画布大小、两层圆环和文字位置（随倍率变）。"""
        cv, size = self.cv, self.px(ICON)
        cv.configure(width=size, height=size)
        g, ring = self.px(1), max(2, self.px(2.5))
        cv.coords(self._guard, g, g, size - g, size - g)
        m = g + self.px(1.5) + ring / 2
        cv.coords(self._oval, m, m, size - m, size - m)
        cv.itemconfigure(self._oval, width=ring)
        cv.coords(self._t_main, size / 2, size / 2)
        cv.coords(self._t_sub, size / 2, size * 0.74)

    def _build_panel(self):
        p = self.panel = tk.Toplevel(self.root)
        p.withdraw()
        p.title(WINDOW_NAME)
        p.overrideredirect(True)
        p.attributes("-topmost", True)
        # 面板不透明：游戏画面花哨时半透明会让文字难认。边框两层：外面 1 像素深黑护边，里面 1 像素细线框
        p.configure(bg=C["edge"])
        frame = tk.Frame(p, bg=C["line"])
        frame.pack(fill="both", expand=True, padx=1, pady=1)
        inner = tk.Frame(frame, bg=C["bg"])
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        # 顶部标题区：略亮一点的底色，下面一道暗金细线和正文分开
        bar = self.head_bar = tk.Frame(inner, bg=C["head"], cursor="fleur")
        bar.pack(fill="x")
        tk.Frame(inner, bg=C["head_line"], height=1).pack(fill="x")
        head = self.head = tk.Frame(bar, bg=C["head"], cursor="fleur")
        head.pack(fill="x")
        self.l_hero = tk.Label(head, text="", font=self.f_head, fg=C["text"], bg=C["head"], anchor="w")
        self.l_gold = tk.Label(head, text="", font=self.f_bold, fg=C["gold"], bg=C["head"])
        # 按钮先摆：标题栏放不下时，挤的是左边的英雄名，按钮不会被裁掉。
        # 从右往左摆，屏幕上从左到右是 [穿透] [详情] [调整] [收起] [退出]
        self._btn_on: set = set()  # 处于按下状态的按钮（「调整」展开时）
        self._head_btns = []
        for text, cmd in (("退出", self._quit), ("收起", self.toggle), ("调整", self.toggle_adjust),
                          ("详情", self._details), ("穿透", lambda: self.set_click_through(True))):
            b = self._make_btn(head, text, cmd)
            b.pack(side="right")
            self._head_btns.append(b)
        self.b_adjust = self._head_btns[2]
        self.l_hero.pack(side="left")
        self.l_gold.pack(side="left")
        # 拖动面板标题栏也能移动（图标跟着走）
        for w in (bar, head, self.l_hero, self.l_gold):
            w.bind("<ButtonPress-1>", self._press)
            w.bind("<B1-Motion>", self._motion)
            w.bind("<ButtonRelease-1>", lambda e: self._release(e, click_toggles=False))

        self._build_adjust(inner)
        self._build_shuffle_bar(inner)
        t = self.txt = tk.Text(inner, wrap="word", font=self.f_body, bg=C["bg"], fg=C["text"], bd=0,
                               highlightthickness=0, cursor="arrow", takefocus=0,
                               selectbackground=C["bg"], inactiveselectbackground=C["bg"])
        t.pack(fill="both", expand=True)
        for tag, opts in {
            "name": {"font": self.f_bold, "foreground": C["text"]},
            "dim": {"foreground": C["dim"]}, "gold": {"foreground": C["gold"]},
            "ok": {"foreground": C["ok"]}, "bad": {"foreground": C["bad"]},
            "warn": {"foreground": C["warn"]}, "info": {"foreground": C["info"]}, "aug": {"foreground": C["aug"]},
            "note": {"foreground": C["note_fg"], "background": C["note_bg"]},
            "entry": {},
        }.items():
            t.tag_configure(tag, **opts)
        for tag, color in (("h_ok", C["ok"]), ("h_warn", C["warn"]), ("h_info", C["info"]), ("h_aug", C["aug"]),
                           ("h_star", C["gold"])):
            t.tag_configure(tag, font=self.f_bold, foreground=color)
        # 「商店选装」折叠头：暗金字的一整行，点一下展开 / 收起图标墙
        t.tag_configure("grid_head", font=self.f_bold, foreground=C["note_fg"])
        t.tag_bind("grid_toggle", "<ButtonRelease-1>", lambda e: self.toggle_grid())
        t.tag_bind("grid_toggle", "<Enter>", lambda e: t.configure(cursor="hand2"))
        t.tag_bind("grid_toggle", "<Leave>", lambda e: t.configure(cursor="arrow"))
        # 「高难路线」折叠头：同样的暗金字，点一下展开 / 收起
        t.tag_configure("route_head", font=self.f_bold, foreground=C["note_fg"])
        t.tag_bind("route_toggle", "<ButtonRelease-1>", lambda e: self.toggle_routes())
        t.tag_bind("route_toggle", "<Enter>", lambda e: t.configure(cursor="hand2"))
        t.tag_bind("route_toggle", "<Leave>", lambda e: t.configure(cursor="arrow"))
        self._layout_panel()
        for seq in ("<Button-1>", "<B1-Motion>", "<Double-1>", "<Triple-1>"):
            t.bind(seq, lambda e: "break")  # 只读展示，禁止选中文字
        # 面板上按住 Ctrl 滚滚轮：调悬浮窗大小（不按 Ctrl 时照常滚动内容）
        for w in (bar, head, self.l_hero, self.l_gold, t, *self._head_btns, *self._adj_widgets,
                  *self._shuffle_widgets):
            w.bind("<Control-MouseWheel>", self._wheel_scale)
        # 面板第一次显示时文字区的实际宽度要等窗口真正铺开后才确定，宽度变化时重新量高度
        self._text_w = 0
        t.bind("<Configure>", self._on_text_configure)
        # 鼠标移到物品名上显示数值卡片
        t.tag_bind("item", "<Enter>", self._tip_enter)
        t.tag_bind("item", "<Motion>", self._tip_enter)
        t.tag_bind("item", "<Leave>", self._tip_leave)
        t.bind("<Leave>", self._tip_leave, add="+")
        # 右键物品名：加入 / 取消关注
        t.tag_bind("item", "<ButtonRelease-3>", self._toggle_watch_at)
        t.configure(state="disabled")

    def _layout_panel(self):
        """面板里随倍率变的内边距、按钮留白、行距和缩进。"""
        px = self.px
        self.head.pack_configure(padx=px(10), pady=(px(6), px(6)))
        self.l_gold.pack_configure(padx=(px(6), 0))
        for b in self._head_btns:
            b.configure(padx=px(6), pady=px(1))
            b.pack_configure(padx=(px(3), 0))
        t = self.txt
        t.configure(padx=px(11), pady=px(3), spacing1=px(2), spacing3=px(1))
        t.pack_configure(pady=(px(4), px(6)))
        t.tag_configure("note", spacing1=px(3), spacing3=px(3))
        t.tag_configure("entry", lmargin2=px(12))
        for tag in ("h_ok", "h_warn", "h_info", "h_aug", "h_star"):
            t.tag_configure(tag, spacing1=px(9), spacing3=px(1))
        t.tag_configure("grid_head", spacing1=px(5), spacing3=px(3))
        t.tag_configure("route_head", spacing1=px(5), spacing3=px(3))
        self._layout_adjust()
        self._layout_shuffle_bar()
        self._layout_search()

    def _make_btn(self, parent, text: str, cmd) -> tk.Label:
        """黑曜石底的小按钮：悬停时亮字 + 金边；处于按下状态（在 _btn_on 里）时暗金边框 + 亮金字。"""
        b = tk.Label(parent, text=text, font=self.f_body, fg=C["dim"], bg=C["btn"], cursor="hand2",
                     highlightthickness=1, highlightbackground=C["line"], highlightcolor=C["line"])
        b.bind("<ButtonRelease-1>", lambda e, c=cmd: c())
        b.bind("<Enter>", lambda e, w=b: w.configure(fg=C["text"], bg=C["btn_hover"], highlightbackground=C["gold"],
                                                      highlightcolor=C["gold"]))
        b.bind("<Leave>", lambda e, w=b: self._style_btn(w))
        return b

    def _style_btn(self, b):
        if b in self._btn_on:
            b.configure(fg=C["note_fg"], bg=C["btn_on"], highlightbackground=C["btn_on_line"],
                        highlightcolor=C["btn_on_line"])
        else:
            b.configure(fg=C["dim"], bg=C["btn"], highlightbackground=C["line"], highlightcolor=C["line"])

    # ---------------------------------------------------------------- 面板里的「调整」调节区
    def _build_adjust(self, inner):
        """标题栏下面的调节区（点「调整」展开，默认收起不占地方）：大小 80%~150%、透明度 40%~100%，
        每行 [名称] [−] 暗金细滑块 [+] 百分比 [重置]，点击、拖动都立即生效并保存。
        调节区不在标题栏里，没绑面板拖动，拖滑块不会把面板一起拖走。"""
        bg = C["adj_bg"]
        adj = self.adj = tk.Frame(inner, bg=bg)
        tk.Frame(adj, bg=C["line"], height=1).pack(side="bottom", fill="x")  # 底部细分隔线
        body = self.adj_body = tk.Frame(adj, bg=bg)
        body.pack(fill="x")
        body.grid_columnconfigure(2, weight=1)
        self._adj: dict[str, dict] = {}
        self._adj_widgets = [adj, body]
        rows = (("scale", "大小", config.FLOAT_SCALE_MIN, config.FLOAT_SCALE_MAX, config.FLOAT_SCALE_STEP,
                 config.FLOAT_SCALE_DEFAULT, self._commit_scale),
                ("opacity", "透明度", config.FLOAT_OPACITY_MIN, config.FLOAT_OPACITY_MAX,
                 config.FLOAT_OPACITY_STEP, config.FLOAT_OPACITY_DEFAULT, self._commit_opacity))
        for r, (key, label, lo, hi, step, default, commit) in enumerate(rows):
            def nudge(d, k=key, st=step, c=commit):
                c(round(self._adj_value(k) + d * st, 2))

            name = tk.Label(body, text=label, font=self.f_body, fg=C["dim"], bg=bg, anchor="w")
            minus = self._make_btn(body, "−", lambda n=nudge: n(-1))
            slider = GoldSlider(body, lo, hi, step, self._adj_value(key), commit, bg)
            plus = self._make_btn(body, "+", lambda n=nudge: n(1))
            val = tk.Label(body, text="", font=self.f_bold, fg=C["note_fg"], bg=bg, width=5, anchor="e")
            reset = self._make_btn(body, "重置", lambda c=commit, d=default: c(d))
            for col, w in enumerate((name, minus, slider.cv, plus, val, reset)):
                w.grid(row=r, column=col, sticky={0: "w", 2: "ew", 4: "e"}.get(col, ""))
            self._adj[key] = {"name": name, "minus": minus, "slider": slider, "plus": plus, "val": val,
                              "reset": reset}
            self._adj_widgets += [name, minus, slider.cv, plus, val, reset]
        self._sync_adjust()

    def _layout_adjust(self):
        """调节区的内边距、按钮留白和滑块尺寸，随悬浮窗大小等比缩放（字体是共用的命名字体，自动跟着变）。"""
        px = self.px
        self.adj_body.pack_configure(padx=px(10), pady=(px(6), px(6)))
        for i, row in enumerate(self._adj.values()):
            pady = (px(4) if i else 0, 0)
            for k in ("minus", "plus", "reset"):
                row[k].configure(padx=px(6), pady=0)
            row["slider"].resize(px(20), max(4, px(6.5)), max(2, px(3)))
            for k, padx in (("name", (0, px(8))), ("minus", (0, px(6))), ("plus", (px(6), px(6))),
                            ("val", (0, px(8))), ("reset", 0)):
                row[k].grid_configure(padx=padx, pady=pady)
            row["slider"].cv.grid_configure(padx=0, pady=pady)

    def _adj_value(self, key: str) -> float:
        return self.user_scale if key == "scale" else self.opacity

    # ---------------------------------------------------------------- 面板底部「神秘洗牌」控制栏
    def _build_shuffle_bar(self, inner):
        bg = C["adj_bg"]
        bar = self.shuffle_bar = tk.Frame(inner, bg=bg)
        tk.Frame(bar, bg=C["line"], height=1).pack(side="top", fill="x")
        row = self.shuffle_row = tk.Frame(bar, bg=bg)
        row.pack(fill="x")
        self.l_shuffle = tk.Label(row, text="神秘洗牌：待命", font=self.f_tiny, fg=C["dim"], bg=bg, anchor="w")
        self.b_shuffle_board = self._make_btn(row, "棋盘", self.toggle_shuffle_board)
        self.b_shuffle = self._make_btn(row, "洗牌追踪", self.toggle_shuffle_track)
        self.b_shuffle_board.pack(side="right")
        self.b_shuffle.pack(side="right")
        self.l_shuffle.pack(side="left", fill="x", expand=True)
        bar.pack(side="bottom", fill="x")
        self._shuffle_widgets = [bar, row, self.l_shuffle, self.b_shuffle, self.b_shuffle_board]

    def _layout_shuffle_bar(self):
        px = self.px
        self.shuffle_row.pack_configure(padx=px(10), pady=(px(4), px(5)))
        for b in (self.b_shuffle, self.b_shuffle_board):
            b.configure(padx=px(6), pady=px(1))
            b.pack_configure(padx=(px(4), 0))

    def _sync_shuffle_bar(self):
        snap = getattr(self, "_shuffle_snap", None)
        board = getattr(self, "shuffle_board", None)
        has_board = board is not None and board.board is not None
        tracking = bool(snap and snap.state in ("REVEAL", "BOX_DROP", "SHUFFLE"))

        if tracking:
            color = C["info"] if snap.state == "REVEAL" else C["warn"]
            self.l_shuffle.configure(text=f"神秘洗牌：{snap.message}", fg=color)
            self.b_shuffle.configure(text="停止追踪")
            self._btn_on.add(self.b_shuffle)
        elif snap and snap.state == "DONE":
            self.l_shuffle.configure(text=f"神秘洗牌：{snap.message}", fg=C["ok"])
            self.b_shuffle.configure(text="洗牌追踪")
            self._btn_on.discard(self.b_shuffle)
        elif snap and snap.state == "FAILED":
            self.l_shuffle.configure(text=f"神秘洗牌：{snap.message}", fg=C["bad"])
            self.b_shuffle.configure(text="洗牌追踪")
            self._btn_on.discard(self.b_shuffle)
        else:
            auto = config.floater_flag(self.cfg.get("floater"), "shuffle_auto") if self.shuffle is not None else False
            hint = "亮牌自动追踪中" if auto else "待命"
            self.l_shuffle.configure(text=f"神秘洗牌：{hint}", fg=C["dim"])
            self.b_shuffle.configure(text="洗牌追踪")
            self._btn_on.discard(self.b_shuffle)
        self._style_btn(self.b_shuffle)

        if has_board:
            if not self.b_shuffle_board.winfo_manager():
                self.b_shuffle_board.pack(side="right", before=self.b_shuffle)
                self.b_shuffle_board.pack_configure(padx=(self.px(4), 0))
            if board.open:
                self._btn_on.add(self.b_shuffle_board)
            else:
                self._btn_on.discard(self.b_shuffle_board)
            self._style_btn(self.b_shuffle_board)
        else:
            self._btn_on.discard(self.b_shuffle_board)
            if self.b_shuffle_board.winfo_manager():
                self.b_shuffle_board.pack_forget()

    def toggle_shuffle_track(self):
        """面板「洗牌追踪」按钮：开始手动追踪，或停止进行中的追踪。"""
        if self.shuffle is None:
            self.l_shuffle.configure(text="神秘洗牌：当前环境不支持读屏", fg=C["bad"])
            return
        if self.shuffle.is_tracking():
            self.shuffle.cancel()
        else:
            self.shuffle.start_manual()
        self._sync_shuffle(self.cfg.get("floater") or {})

    def toggle_shuffle_board(self):
        board = getattr(self, "shuffle_board", None)
        if board is not None and board.board is not None:
            board.toggle()

    def _sync_shuffle(self, f: dict):
        sw = getattr(self, "shuffle", None)
        if sw is None:
            return
        auto = config.floater_flag(f, "shuffle_auto")
        sw.auto_enabled = auto and not self._hidden_user
        snap = sw.snapshot()
        if snap.seq == self._shuffle_seq and auto == self._shuffle_auto_shown:
            return
        self._shuffle_seq = snap.seq
        self._shuffle_auto_shown = auto
        self._shuffle_snap = snap
        self._sync_shuffle_bar()
        if self._view and self._flash_left <= 0:
            self._paint_icon(self._view)
        if snap.board_seq != self._shuffle_board_seq and snap.board is not None:
            self._shuffle_board_seq = snap.board_seq
            self.shuffle_board.set_board(snap.board, partial=snap.partial, show=True)

    def _sync_adjust(self):
        """调节区的滑块和百分比跟当前的大小 / 不透明度对上（详情页、Ctrl+滚轮改了也一样）。"""
        for key, row in self._adj.items():
            v = self._adj_value(key)
            row["slider"].set(v)
            row["val"].configure(text=f"{round(v * 100)}%")

    def toggle_adjust(self, on: bool | None = None):
        """展开 / 收起面板顶部的调节区，并马上按新高度重新摆放面板（不超出屏幕工作区）。"""
        on = (not self.adjust_open) if on is None else bool(on)
        if on == self.adjust_open:
            return
        self.adjust_open = on
        self._hide_tip()
        if on:
            self._btn_on.add(self.b_adjust)
            self._sync_adjust()
            self.adj.pack(fill="x", before=self.txt)
        else:
            self._btn_on.discard(self.b_adjust)
            self.adj.pack_forget()
        self._style_btn(self.b_adjust)
        if self.panel_open and self._visible():
            self._fit_panel()

    def _persist(self, **kw):
        """保存悬浮窗设置：和详情页走同一个入口（app.set_settings 会校验并加锁保存），详情页随后显示新值。"""
        fn = getattr(self.app, "set_settings", None)
        if fn and getattr(self.app, "cfg", None) is self.cfg:
            fn(kw)
        else:
            self._save(**kw)

    def _commit_scale(self, value):
        s = config.clamp_float_scale(value)
        if s is not None and self.set_scale(s):
            self._persist(float_scale=s)

    def _commit_opacity(self, value):
        o = config.clamp_float_opacity(value)
        if o is not None and self.set_opacity(o):
            self._persist(float_opacity=o)

    # ---------------------------------------------------------------- 不透明度
    def set_opacity(self, opacity) -> bool:
        """把悬浮面板、数值卡片和圆标的不透明度改成 opacity（40%~100%），立即生效。没变时返回 False。
        商店框和选取率角标不跟着变，始终不透明。"""
        o = config.clamp_float_opacity(opacity)
        if o is None or o == self.opacity:
            return False
        self.opacity = o
        self._apply_opacity()
        self._sync_adjust()
        self.log(f"悬浮窗不透明度改为 {round(o * 100)}%")
        return True

    def _apply_opacity(self):
        """Windows：用 SetLayeredWindowAttributes 直接设。圆标四角靠颜色键 KEY 抠成透明，必须连颜色键一起设
        （LWA_COLORKEY | LWA_ALPHA），不能用 Tk 的 -alpha，否则四角露出粉色。面板开着鼠标穿透时也保持这个不透明度。"""
        if overlay.IS_WIN:
            overlay.set_opacity(self.icon_hwnd, self.opacity, KEY_RGB)
            overlay.set_opacity(self.panel_hwnd, self.opacity)
            overlay.set_opacity(self.tip_hwnd, self.opacity)
            if getattr(self, "shuffle_board", None) is not None:
                self.shuffle_board.apply_opacity()
            return
        for w in (self.root, getattr(self, "panel", None), getattr(self, "tip", None)):
            if w is not None:
                try:
                    w.attributes("-alpha", self.opacity)
                except tk.TclError:
                    pass
        if getattr(self, "shuffle_board", None) is not None:
            self.shuffle_board.apply_opacity()

    def _build_tip(self):
        tp = self.tip = tk.Toplevel(self.root)
        tp.withdraw()
        tp.title(WINDOW_NAME)
        tp.overrideredirect(True)
        tp.attributes("-topmost", True)
        # 典藏风边框：外层深黑护边 + 内层淡暗金细线，顶上一道暗金微光条
        tp.configure(bg=C["edge"])
        frame = tk.Frame(tp, bg=C["tip_line"])
        frame.pack(fill="both", expand=True, padx=1, pady=1)
        self.tip_glow = tk.Frame(frame, bg=C["tip_glow"], height=self.px(2))
        self.tip_glow.pack(fill="x", padx=1, pady=(1, 0))
        t = self.tip_txt = tk.Text(frame, wrap="word", font=self.f_body, bg=C["tip"], fg=C["text"], bd=0,
                                   highlightthickness=0, cursor="arrow", takefocus=0, width=1, height=1)
        t.pack(fill="both", expand=True, padx=1, pady=(0, 1))
        for tag, opts in {
            "t_name": {"font": self.f_head, "foreground": C["text"]},
            "t_sub": {"foreground": C["gold"]},
            "t_v": {"font": self.f_bold, "foreground": C["stat"]},
            "t_ab": {"font": self.f_bold, "foreground": C["ab"]},
            "t_val": {"font": self.f_bold, "foreground": "#ffffff"},
            "t_dim": {"foreground": C["dim"]},
            "t_hint": {"foreground": C["hint"]},
            "t_pick": {"foreground": C["info"]},
            "t_gap": {},
        }.items():
            t.tag_configure(tag, **opts)
        self._layout_tip()
        self._tip_w = 0
        t.bind("<Configure>", self._on_tip_configure)
        t.configure(state="disabled")
        # Tk 不给从没显示过的窗口排版（文字区宽度一直是 1 像素），第一次悬停会量出几千像素高的卡片。
        # 先在屏幕外显示一次让它按实际宽度排好版，之后隐藏状态下也能量准
        tp.geometry(f"{self.px(TIP_W)}x{self._tip_h}+-32000+-32000")
        tp.deiconify()
        tp.update_idletasks()
        self.tip_hwnd = overlay.make_overlay_window(tp)
        self._apply_opacity()
        tp.withdraw()

    def _layout_tip(self):
        """数值卡片里随倍率变的内边距和行距。"""
        px = self.px
        self.tip_glow.configure(height=px(2))
        t = self.tip_txt
        t.configure(padx=px(11), pady=px(8), spacing1=px(1), spacing3=px(1))
        t.tag_configure("t_ab", spacing1=px(6))
        t.tag_configure("t_gap", spacing1=px(6))

    # ---------------------------------------------------------------- 悬浮窗大小
    def set_scale(self, user_scale) -> bool:
        """把悬浮窗大小改成 user_scale（80%~150%），不用重启：字号、图标、圆标、面板和卡片的尺寸、
        内边距、行距全部按新的 系统 DPI 缩放 × 悬浮窗大小 重算，面板开着时立刻按新尺寸重排。没变时返回 False。"""
        s = config.clamp_float_scale(user_scale)
        if s is None or s == self.user_scale:
            return False
        old = self.px(ICON)
        self.user_scale, self.scale = s, self.dpi_scale * s
        self._hide_tip()
        self._apply_fonts()
        self._images.clear()  # 图标按像素高度缓存，换了倍率要按新尺寸重新生成
        self._layout_icon()
        self._layout_panel()
        self._layout_tip()
        self._sync_adjust()
        size = self.px(ICON)
        screen = (self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        if self._follow:  # 没拖过：仍然贴着游戏画面右边缘
            pos = initial_position(None, size, self.px(16), self._followed_rect, overlay.work_area,
                                   overlay.point_visible, screen)
        else:  # 拖过：圆心不动，整个圆标保持在工作区里
            pos = rescaled_position(self._pos, old, size, overlay.work_area, screen)
        self._pos = pos
        self.root.geometry(f"{size}x{size}+{pos[0]}+{pos[1]}")
        if self._view and self._flash_left <= 0:
            self._paint_icon(self._view)
        self._tip_h = self.px(120)
        self.tip.geometry(f"{self._tip_w_px()}x{self._tip_h}")
        self._panel_h = self.px(160)
        if getattr(self, "shuffle_board", None) is not None:
            self.shuffle_board.apply_scale()
        if self.panel_open and self._visible():
            self._render_panel()  # 按新字号重排内容，量出新高度，重新摆放
        self.log(f"悬浮窗大小改为 {round(s * 100)}%（总缩放 {self.scale:.2f}）")
        return True

    def _wheel_scale(self, e):
        """按住 Ctrl 滚滚轮：每格 ±5%，并保存到设置（详情页的滑块同步显示）。"""
        step = config.FLOAT_SCALE_STEP if e.delta > 0 else -config.FLOAT_SCALE_STEP
        self._commit_scale(round(self.user_scale + step, 2))
        return "break"

    def _panel_w_px(self) -> int:
        left, _, right, _ = self._area()
        return max(self.px(200), min(self.px(PANEL_W), right - left))

    def _tip_w_px(self) -> int:
        left, _, right, _ = self._area()
        return max(self.px(160), min(self.px(TIP_W), right - left))

    def _dota_rect(self):
        """游戏客户区（不在前台也算）；没开游戏、最小化时为 None。"""
        return screencap.client_rect(overlay.find_dota_window()) if overlay.IS_WIN else None

    def _initial_pos(self, size: int) -> tuple[int, int]:
        f = self.cfg.get("floater") or {}
        x, y = f.get("x"), f.get("y")
        saved = (x, y) if isinstance(x, int) and isinstance(y, int) else None
        rect = None if saved else self._dota_rect()
        self._followed_rect = rect
        return initial_position(saved, size, self.px(16), rect, overlay.work_area, overlay.point_visible,
                                (self.root.winfo_screenwidth(), self.root.winfo_screenheight()))

    def _follow_dota(self, now: float):
        """没拖过圆标时：游戏窗口挪了、改了大小（窗口化），圆标跟过去，仍然停在游戏画面右边缘。"""
        if not self._follow or self._drag or now - self._last_follow < FOLLOW_EVERY:
            return
        self._last_follow = now
        rect = self._dota_rect()
        if not rect or rect == self._followed_rect:
            return
        self._followed_rect = rect
        size = self.px(ICON)
        pos = initial_position(None, size, self.px(16), rect, overlay.work_area, overlay.point_visible,
                               (self.root.winfo_screenwidth(), self.root.winfo_screenheight()))
        if pos != self._pos:
            self._pos = pos
            self.root.geometry(f"+{pos[0]}+{pos[1]}")
            self._hide_tip()
            if self.panel_open:
                self._fit_panel()

    # ---------------------------------------------------------------- 绘制
    def _set_hover(self, on: bool):
        self._hover = on
        if self._view and self._flash_left <= 0:
            self._paint_icon(self._view)

    def _paint_icon(self, view: dict, flash: bool = False):
        cv, size = self.cv, self.px(ICON)
        snap = getattr(self, "_shuffle_snap", None)
        tracking = bool(snap and snap.state in ("REVEAL", "BOX_DROP", "SHUFFLE"))
        n = view["badge"]
        if tracking:
            # 神秘洗牌追踪中优先展示实时进度：洗牌关里无法开商店合成，圆标一眼可见正在追踪
            is_shuf = snap.state == "SHUFFLE"
            cv.itemconfigure(self._oval, fill="#122645" if not is_shuf else "#2a2010",
                             outline=C["info"] if not is_shuf else C["gold"])
            cv.itemconfigure(self._t_main, text=f"{snap.round_num}/{snap.total_rounds}" if is_shuf else "洗",
                             fill="#ffffff", font=self.f_bold if is_shuf else self.f_char)
            cv.coords(self._t_main, size / 2, size * 0.42)
            cv.itemconfigure(self._t_sub, text="洗牌中" if is_shuf else "亮牌中",
                             fill=C["note_fg"] if is_shuf else C["info"])
        elif n:
            # 绿色：能从物品栏合成；金色：古董配件已齐，等商店刷出
            ready = view.get("badge_kind") == "ready"
            fill, ring = (C["ready"], C["gold"]) if ready else (C["badge"], C["badge_ring"])
            fg = C["card"] if flash else "#ffffff"
            cv.itemconfigure(self._oval, fill=C["gold"] if flash else fill, outline=ring)
            cv.itemconfigure(self._t_main, text=str(n) if n < 100 else "99+", fill=fg, font=self.f_num)
            cv.coords(self._t_main, size / 2, size * 0.42)
            cv.itemconfigure(self._t_sub, text="待刷出" if ready else "可合成", fill=fg)
        else:
            cv.itemconfigure(self._oval, fill=C["icon_hover"] if self._hover else C["icon"],
                             outline=RING.get(view["state"], RING["wait"]))
            cv.itemconfigure(self._t_main, text="迷", font=self.f_char,
                             fill=C["dim"] if view["state"] == "wait" else C["text"])
            cv.coords(self._t_main, size / 2, size / 2)
            cv.itemconfigure(self._t_sub, text="")

    def _start_flash(self):
        running = self._flash_left > 0
        self._flash_left = 8
        if not running:
            self._flash_step()

    def _flash_step(self):
        if not self._view:
            return
        if self._flash_left <= 0:
            self._paint_icon(self._view)
            return
        self._flash_left -= 1
        self._paint_icon(self._view, flash=self._flash_left % 2 == 1)
        self.root.after(250, self._flash_step)

    def _render_panel(self):
        v = self._view
        if v is None:
            return
        self.l_hero.configure(text=v["header"])
        self.l_gold.configure(text=v["gold_text"])
        t = self.txt
        top = t.yview()[0]  # 刷新内容（比如点图标收藏）后滚动位置不跳回顶部
        t.configure(state="normal")
        self._drop_route_cv()  # 高难路线画布每次重建（下面删文字时它也会被删掉）
        grid = v.get("grid")
        routes = v.get("routes") or []
        opened = bool(grid) and self.grid_open()
        # 图标墙展开着、搜索栏已经嵌在文字区里：只删它前后的文字再重新写，搜索栏和画布原地保留
        # （删掉嵌入的控件 Tk 会把它销毁，重建输入框会打断正在进行的中文输入、丢掉光标）
        keep = opened and self._grid_box_alive() and str(self.grid_box) in t.window_names()
        if keep:
            idx = t.index(self.grid_box)
            t.delete(f"{idx} +1c", "end")
            t.delete("1.0", idx)
            t.mark_set("grid_ins", "1.0")
            t.mark_gravity("grid_ins", "right")  # 在这个标记处插入的文字都排在搜索栏前面
            pos = "grid_ins"
        else:
            if self._search_active:
                self._search_deactivate()
            t.delete("1.0", "end")  # 嵌在文字区里的搜索栏和图标画布会跟着销毁
            self._drop_grid_box()
            pos = "end"
        blocks: list = list(v["lines"])
        if grid or routes:  # 图标墙和高难路线放在顶部提示行（穿透、连接提示）下面、正文上面
            n_notes = 0
            while n_notes < len(blocks) and blocks[n_notes] and blocks[n_notes][0][1] == "note":
                n_notes += 1
            blocks[n_notes:n_notes] = ([None] if grid else []) + (["routes"] if routes else [])
        for i, line in enumerate(blocks):
            last = i == len(blocks) - 1
            if line == "routes":
                self._insert_routes(t, routes)
                pos = "end"
                if not last:
                    t.insert("end", "\n")
                continue
            if line is None:
                self._insert_grid(t, grid, pos, opened, keep)
                pos = "end"
                if not last:
                    t.insert("end", "\n")
                continue
            first = line[0][1] if line else ""
            extra = () if first.startswith("h_") or first == "note" else ("entry",)
            for seg in line:
                text, tag = seg[0], seg[1]
                item = seg[2] if len(seg) > 2 else None
                tags = (tag, *extra) + (("item", f"it:{item}") if item else ())
                if item and tag == "name":
                    img = self._image(item, ITEM_ICON_H)
                    if img is not None:
                        idx = t.index("end-1c" if pos == "end" else pos)
                        t.image_create(pos, image=img, padx=self.px(2), align="center")
                        for tg in tags[1:]:
                            t.tag_add(tg, idx)
                t.insert(pos, text, tags)
            if not last:
                t.insert(pos, "\n", extra)
        t.configure(state="disabled")
        self._fit_panel()
        if top > 0:
            t.yview_moveto(top)
        if self._tip_item:
            self.root.after(60, self._recheck_tip)

    # ---------------------------------------------------------------- 商店选装图标墙
    def grid_open(self) -> bool:
        """图标墙现在该不该展开：玩家点过折叠头就按他选的；否则刚开局（没关注、没合成路线）时展开。"""
        v = self._view
        if not v or not v.get("grid"):
            return False
        return self._grid_user if self._grid_user is not None else bool(v.get("opening"))

    def toggle_grid(self, on: bool | None = None):
        """点折叠头：展开 / 收起图标墙。本英雄期间记住这个选择，换英雄后重新按开局规则来。"""
        self._grid_user = (not self.grid_open()) if on is None else bool(on)
        self._hide_tip()
        if not self._grid_user:
            self._search_deactivate()
        if self.panel_open and self._visible():
            self._render_panel()

    def _grid_avail(self) -> int:
        """图标墙画布宽度：面板宽 − 两层边框 − 文字区左右内边距，再留 1 像素免得被文字区折到下一行。"""
        return max(self.px(60), self._panel_w_px() - 4 - 2 * int(str(self.txt.cget("padx"))) - 1)

    def _insert_grid(self, t: tk.Text, g: dict, pos: str, opened: bool, keep: bool):
        head = ("▾ 商店选装（点图标加 / 取消收藏，按通关局选取率排序）" if opened
                else "▸ 商店选装（点图标加收藏）")
        t.insert(pos, head, ("grid_head", "grid_toggle"))
        if g.get("watched"):
            t.insert(pos, f"  ★ 已收藏 {g['watched']}", ("gold", "grid_toggle"))
        if not opened:
            return
        t.insert(pos, "\n")
        if keep:  # 搜索栏原地保留，只重画下面的图标（大小变了才重新排搜索栏）
            if self._search_scale != self.scale:
                self._layout_search()
            self._draw_grid(g)
            return
        self._make_grid_box()
        self._draw_grid(g)
        t.window_create("end", window=self.grid_box, align="top")

    def _grid_box_alive(self) -> bool:
        b = self.grid_box
        try:
            return b is not None and bool(b.winfo_exists())
        except tk.TclError:
            return False

    def _drop_grid_box(self):
        if self._grid_box_alive():
            self.grid_box.destroy()
        self.grid_box = self.grid_cv = self.search_entry = None
        self._grid_tiles, self._grid_hover, self._grid_shown = [], None, None

    def _make_grid_box(self):
        """图标墙的容器：顶部一行黑曜石搜索栏（放大镜 + 输入框 + 占位提示 + 有字时的 ×），下面是图标画布。
        平时点图标、按钮、拖面板都不会让搜索框获得焦点；只有点在搜索栏上才临时允许面板获得键盘焦点。"""
        t, bg = self.txt, SEARCH_BG
        box = self.grid_box = tk.Frame(t, bg=C["bg"], bd=0, highlightthickness=0)
        bar = self._search_bar = tk.Frame(box, bg=bg, cursor="xterm", highlightthickness=1,
                                          highlightbackground=C["line"], highlightcolor=C["line"])
        bar.pack(fill="x", anchor="w")
        mag = self._search_mag = tk.Canvas(bar, bg=bg, highlightthickness=0, bd=0, width=10, height=10,
                                           cursor="xterm", takefocus=0)
        mag.pack(side="left")
        ent = self.search_entry = tk.Entry(
            bar, textvariable=self._search_var, font=self.f_body, bg=bg, fg=C["text"], relief="flat", bd=0,
            highlightthickness=0, insertbackground=C["note_fg"], selectbackground=C["btn_on_line"],
            selectforeground="#ffffff", takefocus=0, width=8)
        ent.pack(side="left", fill="x", expand=True)
        clear = self._search_clear = tk.Label(bar, text="×", font=self.f_bold, fg=C["dim"], bg=bg, cursor="hand2")
        ph = self._search_ph = tk.Label(bar, text=itemsearch.PLACEHOLDER, font=self.f_body, fg=C["hint"], bg=bg,
                                        cursor="xterm", anchor="w", bd=0, padx=0, pady=0)
        cv = self.grid_cv = tk.Canvas(box, width=self._grid_avail(), height=10, bg=C["bg"], highlightthickness=0,
                                      bd=0, cursor="hand2", takefocus=0)
        cv.pack(anchor="w")
        ent.bind("<ButtonPress-1>", self._search_activate)  # 不拦截：输入框自己的绑定接着摆光标
        for w in (bar, mag, ph):
            w.bind("<ButtonPress-1>", lambda e: (self._search_activate(), "break")[1])
        ent.bind("<Escape>", self._search_escape)
        ent.bind("<FocusOut>", lambda e: self.root.after(40, self._check_search_focus), add="+")
        clear.bind("<ButtonRelease-1>", lambda e: (self.clear_search(), "break")[1])
        clear.bind("<Enter>", lambda e: clear.configure(fg=C["note_fg"]))
        clear.bind("<Leave>", lambda e: clear.configure(fg=C["dim"]))
        for w in (bar, mag, ent, clear, ph):
            w.bind("<MouseWheel>", self._grid_wheel)
            w.bind("<Control-MouseWheel>", self._wheel_scale)
        cv.bind("<Motion>", self._grid_motion)
        cv.bind("<Leave>", self._grid_leave)
        cv.bind("<ButtonRelease-1>", self._grid_click)
        cv.bind("<MouseWheel>", self._grid_wheel)
        cv.bind("<Control-MouseWheel>", self._wheel_scale)
        self._layout_search()

    def _layout_search(self):
        """搜索栏的高度、留白、放大镜和光标粗细随悬浮窗大小等比缩放（字体是共用的命名字体，自动跟着变）。"""
        if not self._grid_box_alive():
            return
        self._search_scale = self.scale
        px = self.px
        lh = self.f_body.metrics("linespace")
        s = max(8, int(round(lh * 0.78)))
        mag = self._search_mag
        mag.configure(width=px(9) + s + px(6), height=s + 2)
        self._search_bar.pack_configure(pady=(px(2), px(7)))
        self.search_entry.pack_configure(ipady=px(3), padx=(0, px(4)))
        self.search_entry.configure(insertwidth=max(1, px(1.5)))
        self._search_clear.configure(padx=px(7), pady=0)
        self._search_sync_ui()

    def _draw_mag(self):
        mag = self._search_mag
        s = int(mag.cget("height")) - 2
        x0, y0, d = self.px(9), 1, s * 0.68
        color = C["note_fg"] if self._search_active else C["dim"]
        w = max(1.5, self.px(1.6))
        mag.delete("all")
        mag.create_oval(x0, y0, x0 + d, y0 + d, outline=color, width=w)
        mag.create_line(x0 + d * 0.86, y0 + d * 0.86, x0 + s * 0.98, y0 + s * 0.98, fill=color, width=w + 0.5,
                        capstyle="round")

    def _search_sync_ui(self):
        """占位提示（没字、没在输入时显示）、× 按钮（有字时显示）、边框颜色（输入时暗金）跟当前状态对上。"""
        if not self._grid_box_alive():
            return
        q = self._search_var.get()
        if q or self._search_active:
            self._search_ph.place_forget()
        else:
            self._search_ph.place(in_=self.search_entry, x=0, rely=0.5, anchor="w")
        if q:
            if not self._search_clear.winfo_manager():
                self._search_clear.pack(side="right", before=self.search_entry)
        elif self._search_clear.winfo_manager():
            self._search_clear.pack_forget()
        line = C["btn_on_line"] if self._search_active else C["line"]
        self._search_bar.configure(highlightbackground=line, highlightcolor=line)
        self._draw_mag()

    def search_query(self) -> str:
        return self._search_var.get()

    def set_search(self, text: str):
        """改搜索词（测试和清空按钮用）；图标网格随后按新词重画。"""
        self._search_var.set(text)

    def clear_search(self):
        self._search_var.set("")
        if self._search_active and self.search_entry is not None:
            self.search_entry.focus_set()

    def _on_search_write(self, *_):
        """每次按键（输入法选好词以后）都触发：合并到空闲时刷新一次，只重画图标画布，不碰输入框。"""
        if self._search_job is None:
            self._search_job = self.root.after_idle(self._apply_search)

    def _apply_search(self):
        self._search_job = None
        self._search_sync_ui()
        v = self._view
        if self.grid_cv is None or not v or not v.get("grid"):
            return
        self._hide_tip()
        self._draw_grid(v["grid"])
        if self.panel_open and self._visible():
            self._fit_panel()

    def _search_activate(self, _e=None):
        """点了搜索栏：临时去掉面板的 WS_EX_NOACTIVATE，激活面板并把键盘焦点给输入框，能正常打英文和中文。"""
        ent = self.search_entry
        if ent is None or self._click_through:
            return
        if not self._search_active:
            self._search_active = True
            self._search_since = time.time()
            fg = overlay.foreground_window()
            self._search_prev_fg = fg if fg != self.panel_hwnd else None
            overlay.allow_focus(self.panel_hwnd, True, self.opacity)
        try:
            ent.focus_force()
        except tk.TclError:
            pass
        self._search_sync_ui()

    def _search_deactivate(self, clear: bool = False, give_back: bool = False):
        """退出输入：马上恢复 WS_EX_NOACTIVATE（之后点图标、按钮又不会抢游戏焦点）。
        give_back：把前台还给点搜索框之前的窗口（通常是 Dota 2），按 Esc 时用。"""
        if clear and self._search_var.get():
            self._search_var.set("")
        if not self._search_active:
            return
        self._search_active = False
        prev, self._search_prev_fg = self._search_prev_fg, None
        overlay.allow_focus(self.panel_hwnd, False, self.opacity)
        try:
            if self.search_entry is not None and self.root.focus_get() is self.search_entry:
                self.panel.focus_set()
        except (KeyError, tk.TclError):
            pass
        self._search_sync_ui()
        if give_back and prev:
            overlay.activate(prev)

    def _search_escape(self, _e=None):
        self._search_deactivate(clear=True, give_back=True)
        return "break"

    def _check_search_focus(self):
        """输入框失去焦点（点回游戏、切到别的窗口）：退出输入状态。"""
        if not self._search_active:
            return
        try:
            f = self.root.focus_get()
        except (KeyError, tk.TclError):
            f = None
        if f is None or f is not self.search_entry:
            self._search_deactivate()

    def _draw_grid(self, g: dict):
        """按搜索词过滤后画图标墙：组标题 + 一格一格的图标瓦片（Dota 2 商店的 88×64 图标等比缩小），
        尺寸全部随悬浮窗大小缩放。没有匹配时画一行柔和的提示。"""
        cv = self.grid_cv
        px = self.px
        tw, th, gap = px(TILE_W), px(TILE_H), max(2, px(TILE_GAP))
        avail = self._grid_avail()
        cols = grid_columns(avail, tw, gap)
        x0 = (avail - (cols * tw + (cols - 1) * gap)) // 2
        shown = self._grid_shown = itemsearch.filter_grid(g, self._search_var.get(), self._en_of)
        cv.delete("all")
        tiles: list[dict] = []
        self._grid_hover = None
        y = 0
        if shown["empty"]:
            hh = px(GRID_HEAD_H) + px(10)
            cv.create_text(avail / 2, hh / 2, text=itemsearch.EMPTY_TEXT, fill=C["hint"], font=self.f_body)
            y = hh
        groups = shown["groups"]
        for gi, grp in enumerate(groups):
            hh = px(GRID_HEAD_H)
            color = {"antique": C["gold"], "item": C["info"]}.get(grp["kind"], C["dim"])
            tid = cv.create_text(x0, y + hh / 2, text=grp["title"], anchor="w", fill=color, font=self.f_bold)
            bx = cv.bbox(tid)[2] if cv.bbox(tid) else x0
            n = f"{len(grp['tiles'])} 件" + (f"，还有 {grp['more']} 件，多输几个字缩小范围" if grp.get("more") else "")
            cv.create_text(bx + px(6), y + hh / 2, text=n, anchor="w", fill=C["hint"], font=self.f_tile)
            y += hh
            for i, tl in enumerate(grp["tiles"]):
                r, c = divmod(i, cols)
                X, Y = x0 + c * (tw + gap), y + r * (th + gap)
                tiles.append(self._draw_tile(cv, tl, X, Y, tw, th))
            rows = -(-len(grp["tiles"]) // cols)
            y += rows * (th + gap) - gap + (px(8) if gi < len(groups) - 1 else px(3))
        cv.configure(width=avail, height=max(1, y))
        self._grid_tiles = tiles

    def _en_of(self, name: str) -> str:
        items = getattr(getattr(self.app, "cat", None), "items", None) or {}
        return (items.get(name) or {}).get("en") or ""

    def _draw_tile(self, cv: tk.Canvas, tl: dict, X: int, Y: int, tw: int, th: int) -> dict:
        """一个格子：图标 + 状态边框（收藏 2px 暖金 / 拥有 翡翠绿 / 古董古铜金细边 / 成品冷灰细边）
        + 右上角金色 ★（已收藏）+ 左上角绿色 ✓（已拥有）+ 右下角选取率小底签。"""
        px = self.px
        cv.create_rectangle(X, Y, X + tw, Y + th, fill=C["icon"], outline="")
        img = self._image(tl["name"], TILE_H)
        if img is not None:
            cv.create_image(X + tw / 2, Y + th / 2, image=img)
        else:  # 没有图标：写短名
            cv.create_text(X + tw / 2, Y + th / 2, text=tl["cn"][:4], fill=C["text"], font=self.f_tile,
                           width=tw - 4)
        if tl["owned"]:  # 已拥有：图标压暗一点
            cv.create_rectangle(X, Y, X + tw, Y + th, fill="#000000", outline="", stipple="gray25")
        if tl["kind"] == "antique" and not tl["watched"] and not tl["owned"]:
            fh = max(2, px(2))
            cv.create_rectangle(X, Y + th - fh, X + tw, Y + th, fill=TILE_FOOT, outline="")
        if tl["watched"]:
            color, width = C["gold"], max(2, px(2))
        elif tl["owned"]:
            color, width = C["ok"], max(2, px(1.5))
        else:
            color, width = TILE_LINE[tl["kind"]], max(1, px(1))
        # 线宽 w 的矩形边框以坐标为中心向两边画：往里收半个线宽，整个框都在格子里
        o = width / 2
        border = cv.create_rectangle(X + o, Y + o, X + tw - o, Y + th - o, outline=color, width=width)
        f = self.f_tile
        lh = f.metrics("linespace")
        if tl["watched"]:
            s = lh + px(1)
            cv.create_rectangle(X + tw - s - width, Y + width, X + tw - width, Y + width + s, fill=TILE_TAG_BG,
                                outline="")
            cv.create_text(X + tw - width - s / 2, Y + width + s / 2, text="★", fill=C["gold"], font=f)
        if tl["owned"]:
            s = lh + px(1)
            cv.create_rectangle(X + width, Y + width, X + width + s, Y + width + s, fill=TILE_TAG_BG, outline="")
            cv.create_text(X + width + s / 2, Y + width + s / 2, text="✓", fill=C["ok"], font=f)
        if tl["pct_text"]:
            w = f.measure(tl["pct_text"]) + 2 * px(2)
            x1, y1 = X + tw - width, Y + th - width
            cv.create_rectangle(x1 - w, y1 - lh, x1, y1, fill=TILE_TAG_BG, outline="")
            cv.create_text(x1 - w / 2, y1 - lh / 2, text=tl["pct_text"], font=f,
                           fill=C["gold"] if tl["hot"] else TILE_PCT_FG)
        return {"name": tl["name"], "rect": (X, Y, X + tw, Y + th), "border": border, "color": color,
                "kind": tl["kind"], "watched": tl["watched"], "owned": tl["owned"], "pct_text": tl["pct_text"]}

    def _grid_hit(self, x: float, y: float) -> int | None:
        for i, tl in enumerate(self._grid_tiles):
            x0, y0, x1, y1 = tl["rect"]
            if x0 <= x < x1 and y0 <= y < y1:
                return i
        return None

    def _set_grid_hover(self, i: int | None):
        if i == self._grid_hover or self.grid_cv is None:
            return
        for j, bright in ((self._grid_hover, False), (i, True)):
            if j is not None and j < len(self._grid_tiles):
                tl = self._grid_tiles[j]
                color = tl["color"]
                if bright:  # 悬停：边框提亮（收藏的金框换成更亮的金）
                    color = C["note_fg"] if tl["watched"] else ("#9bf0c6" if tl["owned"] else TILE_HOVER[tl["kind"]])
                self.grid_cv.itemconfigure(tl["border"], outline=color)
        self._grid_hover = i

    def _grid_motion(self, e):
        i = self._grid_hit(e.x, e.y)
        self._set_grid_hover(i)
        if i is None:
            self._tip_leave()
            return
        if self._tip_hide_job:
            self.root.after_cancel(self._tip_hide_job)
            self._tip_hide_job = None
        name = self._grid_tiles[i]["name"]
        if name != self._tip_item:
            self._render_tip(name)
        self._place_tip(e.y_root)

    def _grid_leave(self, _e=None):
        self._set_grid_hover(None)
        self._tip_leave()

    def _grid_click(self, e):
        i = self._grid_hit(e.x, e.y)
        if i is not None:
            if self._grid_user is None:
                # 开局自动展开时点了图标：本英雄期间保持展开，方便接着挑（不然收藏第一件后图标墙就收起来了）
                self._grid_user = True
            self._toggle_watch_name(self._grid_tiles[i]["name"])
        return "break"

    def _grid_wheel(self, e):
        """图标墙上滚滚轮：照常滚动整个面板（嵌在文字区里的画布默认不把滚轮交给文字区）。"""
        self.txt.yview_scroll(-1 if e.delta > 0 else 1, "units")
        return "break"

    # ---------------------------------------------------------------- 高难路线（折叠区）
    def routes_open(self) -> bool:
        v = self._view
        return bool(v and v.get("routes")) and self._routes_open

    def toggle_routes(self, on: bool | None = None):
        """点「高难路线」折叠头：展开 / 收起（默认收起，不占正文空间）。"""
        self._routes_open = (not self._routes_open) if on is None else bool(on)
        self._hide_tip()
        if self.panel_open and self._visible():
            self._render_panel()

    def _drop_route_cv(self):
        cv = self.route_cv
        self.route_cv, self._route_hits, self._route_hover = None, [], None
        try:
            if cv is not None and cv.winfo_exists():
                cv.destroy()
        except tk.TclError:
            pass

    def _insert_routes(self, t: tk.Text, rows: list):
        opened = self._routes_open
        head = "▾ 高难路线（难6+，点图标收藏，「全收藏」一键加入关注）" if opened else "▸ 高难路线（难6+）"
        t.insert("end", head, ("route_head", "route_toggle"))
        if not opened:
            t.insert("end", f"  {len(rows)} 套", ("dim", "route_toggle"))
            return
        t.insert("end", "\n")
        cv = self.route_cv = tk.Canvas(t, width=self._grid_avail(), height=10, bg=C["bg"], highlightthickness=0, bd=0,
                                       cursor="hand2", takefocus=0)
        cv.bind("<Motion>", self._route_motion)
        cv.bind("<Leave>", self._route_leave)
        cv.bind("<ButtonRelease-1>", self._route_click)
        cv.bind("<MouseWheel>", self._grid_wheel)
        cv.bind("<Control-MouseWheel>", self._wheel_scale)
        self._draw_routes(rows)
        t.window_create("end", window=cv, align="top")

    def _draw_routes(self, rows: list):
        """每套一行：[难7] 时长 + 一排小图标（收藏亮金框 ★、已拥有翡翠绿框、古董古铜金底边）+ 右侧「全收藏」小按钮；
        宽度不够时图标换到下一行。尺寸全部随悬浮窗大小缩放。"""
        cv, px = self.route_cv, self.px
        tw, th, gap = px(ROUTE_W), px(ROUTE_H), max(1, px(ROUTE_GAP))
        avail = self._grid_avail()
        fb, ft = self.f_tile, self.f_tiny
        lh = max(fb.metrics("linespace"), ft.metrics("linespace"))
        badge_w = fb.measure("难00") + px(8)
        time_w = ft.measure("00分00秒")
        btn_h = max(lh + px(4), px(18))
        hits: list[dict] = []
        y = 0
        for ri, r in enumerate(rows):
            label = "已收藏" if r["all_watched"] else "全收藏"
            btn_w = ft.measure("全收藏") + px(14)
            icons_w = len(r["items"]) * (tw + gap) - gap if r["items"] else 0
            x_icons = badge_w + px(5) + time_w + px(6)
            bx1 = avail - 1
            bx0 = bx1 - btn_w
            wrap = x_icons + icons_w + px(6) > bx0
            row_h = (btn_h + px(4) + th) if wrap else max(th, btn_h)
            mid = y + (btn_h / 2 if wrap else row_h / 2)
            fg, bg = ROUTE_DIFF[r["hi"]]
            bh = lh + px(2)
            cv.create_rectangle(0, mid - bh / 2, badge_w, mid + bh / 2, fill=bg, outline="")
            cv.create_text(badge_w / 2, mid, text=f"难{r['diff']}", fill=fg, font=fb)
            cv.create_text(badge_w + px(5), mid, text=r["time"], anchor="w", fill=C["dim"], font=ft)
            done = r["all_watched"]
            rect = cv.create_rectangle(bx0, mid - btn_h / 2, bx1, mid + btn_h / 2,
                                       fill=C["btn"], outline=C["line"] if done else C["btn_on_line"])
            cv.create_text((bx0 + bx1) / 2, mid, text=label, font=ft, fill=C["dim"] if done else C["note_fg"])
            hits.append({"kind": "batch", "row": ri, "rect": (bx0, mid - btn_h / 2, bx1, mid + btn_h / 2),
                         "border": rect, "color": C["line"] if done else C["btn_on_line"], "done": done})
            iy = (y + btn_h + px(4)) if wrap else (y + (row_h - th) / 2)
            ix = 0 if wrap else x_icons
            for i, it in enumerate(r["items"]):
                X, Y = ix + i * (tw + gap), iy
                hits.append(self._draw_route_icon(cv, it, X, Y, tw, th, ri))
            y += row_h + (px(7) if ri < len(rows) - 1 else px(3))
        cv.configure(width=avail, height=max(1, int(y)))
        self._route_hits, self._route_hover = hits, None

    def _draw_route_icon(self, cv: tk.Canvas, it: dict, X, Y, tw: int, th: int, row: int) -> dict:
        px = self.px
        cv.create_rectangle(X, Y, X + tw, Y + th, fill=C["icon"], outline="")
        img = self._image(it["name"], ROUTE_H)
        if img is not None:
            cv.create_image(X + tw / 2, Y + th / 2, image=img)
        else:
            cv.create_text(X + tw / 2, Y + th / 2, text=it["cn"][:3], fill=C["text"], font=self.f_tiny, width=tw - 2)
        if it["owned"]:
            cv.create_rectangle(X, Y, X + tw, Y + th, fill="#000000", outline="", stipple="gray25")
        kind = "antique" if it["antique"] else "item"
        if kind == "antique" and not it["watched"] and not it["owned"]:
            fh = max(1, px(1.5))
            cv.create_rectangle(X, Y + th - fh, X + tw, Y + th, fill=TILE_FOOT, outline="")
        if it["watched"]:
            color, width = C["gold"], max(2, px(2))
        elif it["owned"]:
            color, width = C["ok"], max(2, px(1.5))
        else:
            color, width = TILE_LINE[kind], max(1, px(1))
        o = width / 2
        border = cv.create_rectangle(X + o, Y + o, X + tw - o, Y + th - o, outline=color, width=width)
        if it["watched"]:
            cv.create_text(X + tw - width - px(1), Y + width, text="★", anchor="ne", fill=C["gold"], font=self.f_tiny)
        if it["owned"]:
            cv.create_text(X + width + px(1), Y + width, text="✓", anchor="nw", fill=C["ok"], font=self.f_tiny)
        return {"kind": "item", "row": row, "name": it["name"], "known": it["known"], "rect": (X, Y, X + tw, Y + th),
                "border": border, "color": color, "watched": it["watched"], "owned": it["owned"], "tile_kind": kind}

    def _route_hit(self, x: float, y: float) -> int | None:
        for i, h in enumerate(self._route_hits):
            x0, y0, x1, y1 = h["rect"]
            if x0 <= x < x1 and y0 <= y < y1:
                return i
        return None

    def _set_route_hover(self, i: int | None):
        if i == self._route_hover or self.route_cv is None:
            return
        for j, bright in ((self._route_hover, False), (i, True)):
            if j is None or j >= len(self._route_hits):
                continue
            h = self._route_hits[j]
            color = h["color"]
            if bright:
                if h["kind"] == "batch":
                    color = C["gold"] if not h["done"] else C["line"]
                else:
                    color = C["note_fg"] if h["watched"] else ("#9bf0c6" if h["owned"] else TILE_HOVER[h["tile_kind"]])
            self.route_cv.itemconfigure(h["border"], outline=color)
        self._route_hover = i

    def _route_motion(self, e):
        i = self._route_hit(e.x, e.y)
        self._set_route_hover(i)
        h = self._route_hits[i] if i is not None else None
        if not h or h["kind"] != "item":
            self._tip_leave()
            return
        if self._tip_hide_job:
            self.root.after_cancel(self._tip_hide_job)
            self._tip_hide_job = None
        if h["name"] != self._tip_item:
            self._render_tip(h["name"])
        self._place_tip(e.y_root)

    def _route_leave(self, _e=None):
        self._set_route_hover(None)
        self._tip_leave()

    def _route_click(self, e):
        i = self._route_hit(e.x, e.y)
        if i is None:
            return "break"
        h = self._route_hits[i]
        if h["kind"] == "batch":
            if not h["done"]:
                self.apply_route(h["row"])
        elif h["known"]:
            self._toggle_watch_name(h["name"])
        return "break"

    def apply_route(self, row: int) -> dict | None:
        """「全收藏」：把这套里还没收藏的装备一次加入关注（app.apply_watch_batch，和详情页共用），
        关注区、商店里的金框马上跟着变。面板不抢焦点，游戏照常接收键盘。"""
        rows = (self._view or {}).get("routes") or []
        fn = getattr(self.app, "apply_watch_batch", None)
        if not fn or not (0 <= row < len(rows)) or not rows[row]["names"]:
            return None
        res = fn(None, list(rows[row]["names"]), False)
        if res and res.get("ok"):
            self.refresh(force=True)
        return res

    # ---------------------------------------------------------------- 图标与数值卡片
    def _image(self, name: str, height: int):
        """面板/卡片里用的物品图标（按 DPI 缩放到指定高度），拿不到时返回 None。"""
        key = (name, height)
        if key not in self._images:
            img = None
            data = self.icons.png(name, self.px(height)) if self.icons else None
            if data:
                try:
                    img = tk.PhotoImage(master=self.root, data=base64.b64encode(data).decode("ascii"), format="png")
                except tk.TclError:
                    img = None
            self._images[key] = img
        return self._images[key]

    def _item_at(self, x: int, y: int) -> str | None:
        for tg in self.txt.tag_names(f"@{x},{y}"):
            if tg.startswith("it:"):
                return tg[3:]
        return None

    def _tip_enter(self, event):
        name = self._item_at(event.x, event.y)
        if not name:
            return
        if self._tip_hide_job:
            self.root.after_cancel(self._tip_hide_job)
            self._tip_hide_job = None
        if name != self._tip_item:
            self._render_tip(name)
        self._place_tip(event.y_root)

    def _tip_leave(self, _event=None):
        if self._tip_item and not self._tip_hide_job:
            self._tip_hide_job = self.root.after(150, self._hide_tip)

    def _hide_tip(self):
        self._tip_hide_job = None
        self._tip_item = None
        self.tip.withdraw()

    def _recheck_tip(self):
        """面板内容刷新后，鼠标下面可能已经不是那件物品了。"""
        if not self._tip_item:
            return
        px, py = self.root.winfo_pointerxy()
        name = None
        cv = self.grid_cv
        if self.panel_open and cv is not None and cv.winfo_exists() and cv.winfo_ismapped():
            gx, gy = px - cv.winfo_rootx(), py - cv.winfo_rooty()
            if 0 <= gx < cv.winfo_width() and 0 <= gy < cv.winfo_height():
                i = self._grid_hit(gx, gy)
                self._set_grid_hover(i)
                name = self._grid_tiles[i]["name"] if i is not None else None
        rc = self.route_cv
        if name is None and self.panel_open and rc is not None and rc.winfo_exists() and rc.winfo_ismapped():
            gx, gy = px - rc.winfo_rootx(), py - rc.winfo_rooty()
            if 0 <= gx < rc.winfo_width() and 0 <= gy < rc.winfo_height():
                i = self._route_hit(gx, gy)
                self._set_route_hover(i)
                h = self._route_hits[i] if i is not None else None
                name = h["name"] if h and h["kind"] == "item" else None
        t = self.txt
        x, y = px - t.winfo_rootx(), py - t.winfo_rooty()
        inside = 0 <= x < t.winfo_width() and 0 <= y < t.winfo_height()
        if name is None:
            name = self._item_at(x, y) if inside and self.panel_open else None
        if not name:
            self._hide_tip()
        elif name != self._tip_item:
            self._render_tip(name)
            self._place_tip(py)

    def _render_tip(self, name: str):
        cat = self.app.cat
        it = cat.items.get(name) or {}
        st = it.get("stats") or {}
        t = self.tip_txt
        t.configure(state="normal")
        t.delete("1.0", "end")
        img = self._image(name, TIP_ICON_H)
        if img is not None:
            t.image_create("end", image=img, align="center")
            t.insert("end", "  ")
        t.insert("end", cat.cn(name), "t_name")
        sub = (["古董"] if it.get("kind") == "antique" else []) + ([f"{_fmt(cat.price(name))} 金"] if cat.price(name) else [])
        if sub:
            t.insert("end", "  " + " · ".join(sub), "t_sub")
        for i, line in enumerate(st.get("lines") or []):
            t.insert("end", "\n", ("t_gap",) if i == 0 else ())
            t.insert("end", line["sign"] + line["value"], "t_v")
            t.insert("end", " " + line["label"])
        for ab in st.get("abilities") or []:
            if ab.get("title"):
                t.insert("end", "\n" + ab["title"], "t_ab")
            t.insert("end", "\n", () if ab.get("title") else ("t_gap",))
            self._insert_marked(ab.get("text", ""))
        cd = [x for x in (st.get("cooldown") and f"冷却 {st['cooldown']} 秒",
                          st.get("manacost") and f"魔法消耗 {st['manacost']}") if x]
        if cd:
            t.insert("end", "\n" + " · ".join(cd), ("t_dim", "t_gap"))
        for note in st.get("notes") or []:
            t.insert("end", "\n", ("t_gap",))
            self._insert_marked(note, "t_dim")
        recipes = it.get("recipes") or []

        def route(r):
            return " + ".join(cat.cn(p.rstrip("*")) for p in r["parts"]) + (f" + 卷轴 {_fmt(r['scroll'])}" if r["scroll"] else "")

        if len(recipes) == 1:
            t.insert("end", "\n合成：" + route(recipes[0]), ("t_dim", "t_gap"))
        elif recipes:  # 多套配方（极、臂甲、动力鞋……）全部列出
            t.insert("end", f"\n合成（{len(recipes)} 种配方任选一种）：", ("t_dim", "t_gap"))
            for r in recipes:
                t.insert("end", "\n· " + route(r), ("t_dim",))
        if cat.shop_only(name) and recipes:
            t.insert("end", "\n不能从物品栏合成，配件齐了也要等商店刷出它", ("t_dim", "t_gap"))
        line = pick_text(self._pick(name, it.get("kind")))
        if line:
            t.insert("end", "\n" + line, ("t_pick", "t_gap"))
        if getattr(self.app, "watchlist", None) is not None:
            t.insert("end", "\n左键商店选装、高难路线里的图标，右键物品名：加入 / 取消收藏", ("t_hint", "t_gap"))
        t.configure(state="disabled")
        self._tip_item = name
        self._fit_tip()

    def _pick(self, name: str, kind: str | None) -> dict | None:
        meta = getattr(self.app.cat, "meta", None)
        if not meta:
            return None
        if kind == "souvenir":
            return meta.souvenir(self._hero_npc, name)
        return meta.item(self._hero_npc, name)

    def _insert_marked(self, text: str, base: str | None = None):
        """说明文字里 ⟦数值⟧ 加粗显示。"""
        t = self.tip_txt
        for i, part in enumerate(re.split(f"[{VAL_OPEN}{VAL_CLOSE}]", text)):
            if part:
                t.insert("end", part, ("t_val",) if i % 2 else ((base,) if base else ()))

    def _on_tip_configure(self, e):
        if e.width != self._tip_w:
            self._tip_w = e.width
            if self._tip_item:
                self.root.after_idle(self._refit_tip)

    def _refit_tip(self):
        """文字区宽度变了（比如系统缩放变化）：重量高度，并按新高度重新摆放卡片。"""
        self._fit_tip()
        if self._tip_item and self.tip.winfo_viewable():
            self._place_tip(self._tip_y)

    def _fit_tip(self):
        """按当前内容量出卡片高度，存到 _tip_h，由 _place_tip 使用。"""
        t = self.tip_txt
        self.tip.update_idletasks()
        try:
            t.tk.call(t._w, "sync")
        except tk.TclError:
            pass
        res = t.count("1.0", "end", "ypixels")
        if isinstance(res, tuple):
            res = res[0]
        _, top, _, bottom = self._area()
        # 文字高度 + 上下内边距 + 两层边框和顶上的微光条
        self._tip_h = max(self.px(40), min(int(res or 0) + 2 * int(str(t.cget("pady"))) + self.px(6) + 3,
                                           int((bottom - top) * 0.8)))

    def _place_tip(self, y_root: int):
        self._tip_y = y_root
        w, h = self._tip_w_px(), self._tip_h
        panel_x, panel_w = self.panel.winfo_rootx(), self.panel.winfo_width()
        left, top, right, bottom = self._area()
        gap = self.px(6)
        # 面板开在图标左边时，卡片放在面板左边；反之放在右边
        x = panel_x - gap - w if self._pos[0] > panel_x else panel_x + panel_w + gap
        if x < left or x + w > right:
            x = max(left, min(x, right - w))
        y = max(top, min(y_root - self.px(24), bottom - h))
        self.tip.geometry(f"{w}x{h}+{int(x)}+{int(y)}")
        if not self.tip.winfo_viewable():
            self.tip.update_idletasks()  # 隐藏状态下先挪到新位置，免得在上次的位置闪一下
            self.tip.deiconify()
            self.tip.update_idletasks()
            self.tip_hwnd = overlay.make_overlay_window(self.tip)
            if overlay.IS_WIN:
                overlay.set_opacity(self.tip_hwnd, self.opacity)

    def _fit_panel(self):
        """按内容调整面板高度：先按固定宽度排版，再量出文字实际占用的像素高度。"""
        p, t = self.panel, self.txt
        p.geometry(f"{self._panel_w_px()}x{self._panel_h}")
        p.update_idletasks()
        try:
            t.tk.call(t._w, "sync")
        except tk.TclError:
            pass
        res = t.count("1.0", "end", "ypixels")
        if isinstance(res, tuple):
            res = res[0]
        text_h = int(res or 0) + 2 * int(str(t.cget("pady"))) + self.px(10)
        head_h = self.head_bar.winfo_reqheight() + 1 + 4  # 标题区 + 分隔线 + 两层边框
        if self.adjust_open:
            head_h += self.adj.winfo_reqheight()  # 展开的调节区
        if getattr(self, "shuffle_bar", None) is not None:
            head_h += self.shuffle_bar.winfo_reqheight()  # 底部神秘洗牌栏
        _, top, _, bottom = self._area()
        self._panel_h = max(self.px(80), min(head_h + text_h, int((bottom - top) * MAX_PANEL_RATIO)))
        self._place_panel()

    def _on_text_configure(self, e):
        if e.width != self._text_w:
            self._text_w = e.width
            if self.panel_open:
                self.root.after_idle(self._fit_panel)

    def _area(self) -> tuple[int, int, int, int]:
        s = self.px(ICON)
        cx, cy = self._pos[0] + s // 2, self._pos[1] + s // 2
        return overlay.work_area(cx, cy) or (0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())

    def _place_panel(self):
        s, w, h = self.px(ICON), self._panel_w_px(), self._panel_h
        ix, iy = self._pos
        left, top, right, bottom = self._area()
        gap = self.px(6)
        # 图标在屏幕右半边时面板开在左侧，反之开在右侧
        x = ix - gap - w if ix + s / 2 > (left + right) / 2 else ix + s + gap
        x = max(left, min(x, right - w))
        y = max(top, min(iy, bottom - h))
        self.panel.geometry(f"{w}x{h}+{int(x)}+{int(y)}")

    # ---------------------------------------------------------------- 交互
    def toggle(self):
        if self.panel_open:
            self._search_deactivate()  # 收起面板：马上恢复不抢焦点
            self._hide_tip()
            self.panel.withdraw()
            self.panel_open = False
        else:
            self.panel_open = True
            if self._visible():
                self._show_panel()
            if self._view is None:
                self.refresh(force=True)
            else:
                self._render_panel()
        self._save(expanded=self.panel_open)

    def _show_panel(self):
        self._place_panel()
        self.panel.deiconify()
        self.panel.update_idletasks()
        self.panel_hwnd = overlay.make_overlay_window(self.panel)
        overlay.set_click_through(self.panel_hwnd, self._click_through, self.opacity)
        if overlay.IS_WIN:
            overlay.set_opacity(self.panel_hwnd, self.opacity)

    def _visible(self) -> bool:
        return not (self._hidden_user or self._hidden_auto)

    def _apply_visibility(self):
        """按「快捷键隐藏」和「切出游戏自动隐藏」显示或隐藏圆标、面板和卡片。
        已经是要的状态时什么都不做：反复 withdraw / deiconify 正是「窗口弹出又关闭」的来源之一。
        重新显示前先把位置设好，再 deiconify，窗口不会先在左上角 (0,0) 或旧位置闪一下；
        显示后马上补上不抢焦点、不进任务栏、置顶的样式（SWP_NOACTIVATE）。"""
        want = self._visible()
        if want == self._shown_now:
            return
        self._shown_now = want
        if want:
            size = self.px(ICON)
            self.root.geometry(f"{size}x{size}+{self._pos[0]}+{self._pos[1]}")
            self.root.update_idletasks()
            self.root.deiconify()
            self.root.update_idletasks()
            self.icon_hwnd = overlay.make_overlay_window(self.root)
            if overlay.IS_WIN:
                overlay.set_opacity(self.icon_hwnd, self.opacity, KEY_RGB)
            if self.panel_open:
                self._show_panel()
                self._render_panel()
        else:
            self._search_deactivate()
            self._hide_tip()
            self.panel.withdraw()
            self.root.withdraw()
        board = getattr(self, "shuffle_board", None)
        if board is not None:
            board.apply_visibility()

    def set_click_through(self, on: bool, save: bool = True):
        """面板鼠标穿透：点击和悬停都落到游戏上。圆标不受影响，点圆标或按快捷键恢复。"""
        if on == self._click_through:
            return
        self._click_through = on
        if on:
            self._search_deactivate()
            self._hide_tip()
        overlay.set_click_through(self.panel_hwnd, on, self.opacity)  # 开关穿透都保持当前不透明度
        if save:
            self._save(click_through=on)
        self.refresh(force=True)  # 面板顶部的提示行跟着变

    def _on_hotkey(self, name: str):
        if name == "hide":
            self._hidden_user = not self._hidden_user
            self._apply_visibility()
        elif name == "toggle":
            if self._hidden_user:  # 隐藏状态下按「展开」：先显示出来并展开面板
                self._hidden_user = False
                if not self.panel_open:
                    self.panel_open = True
                    self._save(expanded=True)
                self._apply_visibility()
            else:
                self.toggle()
        elif name == "click_through":
            self.set_click_through(not self._click_through)
        elif name == "shuffle":
            if self.shuffle is not None and self.shuffle.is_tracking():
                self.shuffle.cancel()
                self._sync_shuffle(self.cfg.get("floater") or {})
            elif getattr(self, "shuffle_board", None) is not None and self.shuffle_board.open:
                self.shuffle_board.close()
            elif self.shuffle is not None:
                self.shuffle.start_manual()
                self._sync_shuffle(self.cfg.get("floater") or {})

    def _poll_keys(self):
        if self._stop:
            return
        for name in self.hk.take() if self.hk else ():
            try:
                self._on_hotkey(name)
            except Exception as e:  # noqa: BLE001 - 快捷键出错不能让悬浮窗退出
                self.log(f"处理快捷键出错：{e!r}")
        self.root.after(60, self._poll_keys)

    def _toggle_watch_at(self, event):
        self._toggle_watch_name(self._item_at(event.x, event.y))

    def _toggle_watch_name(self, name: str | None):
        """加入 / 取消收藏（关注）。和详情页共用 app.toggle_watch：关注区、商店里的金框跟着刷新。"""
        fn = getattr(self.app, "toggle_watch", None)
        if name and fn and fn(name) is not None:
            self.refresh(force=True)

    def _press(self, e):
        self._drag = [e.x_root, e.y_root, self._pos[0], self._pos[1], False]

    def _motion(self, e):
        d = self._drag
        if not d:
            return
        dx, dy = e.x_root - d[0], e.y_root - d[1]
        if not d[4] and abs(dx) + abs(dy) < self.px(5):
            return
        d[4] = True
        self._pos = (d[2] + dx, d[3] + dy)
        self.root.geometry(f"+{self._pos[0]}+{self._pos[1]}")
        self._hide_tip()
        if self.panel_open:
            self._place_panel()

    def _release(self, e, click_toggles: bool):
        d, self._drag = self._drag, None
        if not d:
            return
        if d[4]:
            self._follow = False  # 玩家自己放过位置：以后按保存的位置，不再跟着游戏窗口
            self._save(x=self._pos[0], y=self._pos[1])
        elif click_toggles:
            if self._click_through and self.panel_open:
                self.set_click_through(False)  # 穿透中点圆标：先恢复面板可以操作
            else:
                self.toggle()

    def _details(self):
        try:
            self.open_details()
        except Exception as e:  # noqa: BLE001
            self.log(f"打开详情页失败：{e!r}")

    def _quit(self):
        self._stop = True

    def request_stop(self):
        """可从信号处理函数里调用；实际关闭在下一次定时刷新时执行。"""
        self._stop = True

    def _save(self, **kw):
        update = getattr(self.app, "update_config", None)
        if update and getattr(self.app, "cfg", None) is self.cfg:
            update("floater", **kw)  # 和详情页的设置共用一把锁，避免互相覆盖
            return
        f = dict(self.cfg.get("floater") or {})
        f.update(kw)
        self.cfg["floater"] = f
        try:
            self.save_cfg(self.cfg)
        except OSError:
            pass

    # ---------------------------------------------------------------- 刷新
    def refresh(self, force: bool = False):
        adv = self.app.advice()
        self._hero_npc = (adv.get("hero") or {}).get("npc")
        if self._hero_npc != self._grid_hero:  # 换了英雄：图标墙重新按开局规则自动展开 / 收起，搜索词清空
            self._grid_hero = self._hero_npc
            self._grid_user = None
            self._search_deactivate(clear=True)
        if self.shop is not None:
            self.shop.update(adv)
            if self._marks_state and self._marks_state[1]:
                adv["shop_seen"] = seen_summary(self.shop.snapshot()[1])
        s = adv.setdefault("settings", {})
        s["click_through"] = self._click_through
        if self.hk:
            s["hotkeys"] = self.hk.status
        view = compose(adv)
        if not force and view == self._view:
            return
        names = set(view["craft_names"]) | set(view.get("ready_names") or [])
        new = self._prev_craft is not None and bool(names - self._prev_craft)
        self._prev_craft = names
        self._view = view
        if new:
            self._start_flash()
        elif self._flash_left <= 0:
            self._paint_icon(view)
        if self.panel_open:
            self._render_panel()

    def _sync_marks(self, f: dict, now: float):
        """把读屏的结果（商店框、纪念品选取率角标）画到游戏上。关掉设置、按快捷键隐藏、切出游戏时立刻撤掉。"""
        on = config.floater_flag(f, "shop_marks") and not self._hidden_user
        sv_on = config.floater_flag(f, "souvenir_hints") and not self._hidden_user
        pick_on = config.floater_flag(f, "shop_pick_hints") and not self._hidden_user
        self.shop.enabled, self.shop.souvenir_enabled = on, sv_on
        self.shop.pick_enabled = pick_on
        ver, marks = self.shop.snapshot()
        hver, hints = self.shop.hint_snapshot()
        clip = self.shop.rect
        if (marks or hints) and overlay.IS_WIN and (on or sv_on or pick_on):
            # 读屏线程最多一秒后才发现切出了游戏、或者窗口化时游戏窗口被拖走 / 改了大小，这里先撤，不留在旧位置。
            # 前台短暂离开 Dota（Steam 通知、点了悬浮面板的搜索框）时按防抖后的结果，用最近的游戏窗口核对位置，
            # 不会撤掉又马上摆回来（闪一下）
            fg = overlay.foreground_dota()
            gate = getattr(self, "_front", None)
            if fg is None and gate is not None and gate.front:
                fg = getattr(self, "_dota_hwnd", None)
            if fg is None or self.shop.stale(screencap.client_rect(fg)):
                on = sv_on = pick_on = False
        # 两种角标各听各的开关：商店装备（basis=win）和纪念品（basis=n5）
        hints = [h for h in hints if (pick_on if h.basis == "win" else sv_on)]
        state = (ver, on, hver, sv_on, pick_on)
        if state != self._marks_state:
            self._marks_state = state
            self.marks.show(marks if on else [])
            self.badges.show(hints, clip)
            if (on and marks) or hints:
                self._marks_raised = now
            if on and marks:
                self.root.after(MARK_CHECK_DELAY, lambda ms=list(marks): self._verify_marks(ms))
            if hints:
                self.root.after(MARK_CHECK_DELAY, lambda hs=list(hints): self._verify_hints(hs))
            self.refresh()  # 面板里「商店里能买」那一行跟着变
        elif (self.marks.shown() or self.badges.shown()) and now - self._marks_raised >= MARK_RAISE_EVERY:
            # 游戏窗口被激活时可能压到框上面：框显示着的时候每秒重新置顶一次
            self._marks_raised = now
            self.marks.keep_on_top()
            self.badges.keep_on_top()

    def _verify_hints(self, hints: list):
        """角标摆出来以后截屏看一眼每个角标的上边框：颜色对得上，才说明角标真的显示在游戏上面了。结果变了才记日志。"""
        if not overlay.IS_WIN or self.badges is None or not self.badges.shown():
            return
        placed = list(self.badges.placed)
        seen = 0
        for X, Y, bw, bh, style in placed:
            x, y = shopscan.hint_probe(X, Y, bw)
            img = screencap.grab(x, y, 1, 1)
            px = img.pixel(x, y) if img else None
            if px and max(abs(a - b) for a, b in zip(px, shopscan.HINT_RGB[style])) <= 40:
                seen += 1
        result = (len(placed), seen, tuple(p[:4] for p in placed[:1]))
        if result != self._hints_checked:
            self._hints_checked = result
            first = placed[0] if placed else None
            where = ""
            if first and hints:
                above = first[1] + first[3] <= hints[0].rect[1]
                where = f"，第一个在 {first[0]},{first[1]} {first[2]}×{first[3]}（图标{'上方' if above else '下方'}）"
            shop_n = sum(1 for h in hints[:len(placed)] if h.basis == "win")
            kinds = "、".join(x for x in (shop_n and f"商店装备 {shop_n} 个",
                                          len(placed) - shop_n and f"纪念品 {len(placed) - shop_n} 个") if x)
            self.log(f"选取率角标：摆出 {len(placed)} 个（{kinds}），截屏核对看得见 {seen} 个{where}" +
                     ("" if seen == len(placed) else f"（{self.badges.describe()}）"))

    def _verify_marks(self, marks: list):
        """框摆出来以后截屏看一眼每个框的框线：颜色对得上，才说明框真的显示在游戏上面了。结果变了才记日志。"""
        if not overlay.IS_WIN or self.marks is None or not self.marks.shown():
            return
        seen = 0
        for m in marks:
            x, y = shopscan.frame_probe(m.rect, m.kind)
            img = screencap.grab(x, y, 1, 1)
            px = img.pixel(x, y) if img else None
            if px and max(abs(a - b) for a, b in zip(px, shopscan.MARK_RGB.get(m.kind, (0, 0, 0)))) <= 40:
                seen += 1
        result = (len(marks), seen)
        if result != self._marks_checked:
            self._marks_checked = result
            self.log(f"商店框：摆出 {len(marks)} 个，截屏核对看得见 {seen} 个" +
                     ("" if seen == len(marks) else f"（{self.marks.describe()}）"))

    def _tick(self):
        if self._stop:
            if self.hk:
                self.hk.close()
            if self.shop is not None:
                self.shop.stop()
            if getattr(self, "shuffle", None) is not None:
                self.shuffle.stop()
            self.root.destroy()
            return
        now = time.time()
        try:
            f = self.cfg.get("floater") or {}
            if config.float_scale(f) != self.user_scale:  # 详情页拖了「悬浮窗大小」滑块
                self.set_scale(config.float_scale(f))
            if config.float_opacity(f) != self.opacity:  # 详情页拖了「悬浮窗不透明度」滑块
                self.set_opacity(config.float_opacity(f))
            if bool(f.get("click_through")) != self._click_through:  # 详情页改了设置
                self.set_click_through(bool(f.get("click_through")), save=False)
            running, kind = overlay.dota_focus()
            if kind == "dota":
                self._dota_hwnd = overlay.foreground_window()
            away = self._front.update(running, kind)  # 防抖：焦点短暂抖动不算切出游戏
            auto = bool(f.get("only_with_dota")) and away  # 没开游戏时照常显示
            if auto != self._hidden_auto:
                self._hidden_auto = auto
                self._apply_visibility()
            if self.shop is not None:
                self._sync_marks(f, now)
            if getattr(self, "shuffle", None) is not None:
                self._sync_shuffle(f)
            self._follow_dota(now)
            if self._search_active and overlay.IS_WIN and now - self._search_since > 1.0 \
                    and overlay.foreground_window() != self.panel_hwnd:
                self._search_deactivate()  # 漏掉了失焦事件（比如 Alt+Tab 回游戏）：兜底恢复不抢焦点
            v = self.app.version
            if v != self._seen or now - self._last_refresh >= 2:
                self._seen, self._last_refresh = v, now
                self.refresh()
            if now - self._last_top >= 3 and self._visible():
                self._last_top = now
                overlay.keep_topmost(self.icon_hwnd)
                if self.panel_open:
                    overlay.keep_topmost(self.panel_hwnd)
                if self._tip_item:
                    overlay.keep_topmost(self.tip_hwnd)
                if self.marks is not None:
                    self.marks.keep_on_top()
                if self.badges is not None:
                    self.badges.keep_on_top()
                if getattr(self, "shuffle_board", None) is not None:
                    self.shuffle_board.keep_on_top()
        except Exception as e:  # noqa: BLE001 - 刷新出错不能让图标消失
            if not self._err_logged:
                self._err_logged = True
                self.log(f"悬浮图标刷新出错：{e!r}")
        self.root.after(250, self._tick)

    def run(self):
        self.refresh(force=True)
        if (self.cfg.get("floater") or {}).get("expanded"):
            self.toggle()
        self.root.after(250, self._tick)
        self.root.after(60, self._poll_keys)
        self.root.mainloop()
