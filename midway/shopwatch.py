"""后台读商店：Dota 2 在前台、有关注的物品时，每隔半秒到一秒截一次商店那块画面，认出商品，算出要画的框。

只截屏、不读游戏内存。框由悬浮窗（Tk 线程）去画，这里只给出结果：snapshot() 返回屏幕坐标的框。
游戏窗口的客户区每次重新取：窗口化时拖动窗口、改大小都会马上跟着变（rect 记着这些框是按哪个客户区算的）。
"""
from __future__ import annotations

import threading
import time
from dataclasses import replace

from . import overlay, screencap, shopscan

INTERVAL_OPEN = 0.5  # 认出商店以后的截屏间隔（秒）
INTERVAL_IDLE = 1.0  # 没认出商店时（全宽搜索另有 shopscan.FULL_EVERY 限制）
HOLD = 1.2  # 短暂认不出（比如鼠标悬停弹出的说明挡住了图标）时，框保留这么久


class ShopWatcher:
    def __init__(self, cat, icons, log=print, grab_window=None, foreground=None, clock=time.time):
        self.cat = cat
        self.icons = icons
        self.log = log
        self.templates = shopscan.Templates(self._load_icon)
        self.scanner = shopscan.Scanner(self.templates)
        self.parts_of = shopscan.parts_lookup(cat)
        # 测试时可以换掉：找前台的 Dota 窗口、按窗口取截图函数
        self._foreground = foreground or self._dota_window
        self._grab_window = grab_window or screencap.window_grabber
        self._clock = clock
        self.enabled = True
        self._lock = threading.Lock()
        self._want: tuple | None = None  # (needs, 成品候选, 限时特惠候选)
        self._want_key = None
        self.marks: list[shopscan.Mark] = []  # 屏幕坐标
        self.rect: tuple | None = None  # 这些框是按哪个游戏客户区 (x, y, 宽, 高) 算的
        self.version = 0
        self._last_seen = 0.0
        self._last_offers: tuple | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._err_logged = False

    # ---- 线程外调用 ----
    def update(self, adv: dict) -> None:
        """悬浮窗每次刷新建议时调用：记下关注的物品、它们缺的东西，以及商店里可能出现的物品。"""
        hero = (adv.get("hero") or {}).get("id") or (adv.get("hero") or {}).get("npc")
        watch = tuple(e["name"] for e in adv.get("watch") or [])
        needs = shopscan.needs_from_advice(adv, expand=self.parts_of)
        key = (hero, watch, tuple(sorted(needs["watch"])), tuple(sorted((k, tuple(v)) for k, v in needs["part"].items())))
        if key == self._want_key:
            return
        names = shopscan.candidate_names(self.cat, adv) if hero else []
        limited = [x["name"] for x in (adv.get("limited") or {}).get("items") or []]
        prefer = frozenset(needs["watch"]) | frozenset(needs["part"])
        with self._lock:
            self._want_key = key
            self._want = (needs, names, limited, prefer)

    def snapshot(self) -> tuple[int, list]:
        with self._lock:
            return self.version, list(self.marks)

    def stale(self, rect: tuple | None) -> bool:
        """有框、但游戏客户区已经不是算框时的那个了（窗口被拖动、改了大小、最小化）：框要先撤掉，等下一次读屏。"""
        with self._lock:
            return bool(self.marks) and tuple(rect or ()) != tuple(self.rect or ())

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="shop-watch", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    # ---- 后台线程 ----
    def _load_icon(self, name: str):
        png = self.icons.png(name) if self.icons else None
        return shopscan.png_rgba(png) if png else None

    @staticmethod
    def _dota_window():
        hwnd = overlay.foreground_dota()
        return screencap.client_rect(hwnd) if hwnd else None

    def _publish(self, marks: list, rect: tuple | None = None) -> None:
        with self._lock:
            rect = tuple(rect) if marks and rect else None
            if marks != self.marks or rect != self.rect:
                self.marks, self.rect = marks, rect
                self.version += 1

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                delay = self.step()
            except Exception as e:  # noqa: BLE001 - 读屏出错不能影响助手其他功能
                if not self._err_logged:
                    self._err_logged = True
                    self.log(f"商店读屏出错（之后不再提示）：{e!r}")
                self._publish([])
                delay = 5.0
            self._stop.wait(delay)

    def step(self) -> float:
        """截一次屏、认一次商店，返回下次之前要等多久。"""
        with self._lock:
            want = self._want
        if not self.enabled or not want or not want[3] or not want[1]:  # 没有关注的东西，或者不知道英雄
            self._publish([])
            return INTERVAL_IDLE
        rect = self._foreground()
        if not screencap.usable(rect):  # 不在前台、最小化，或者窗口化时被拖得太小
            self._publish([])
            return INTERVAL_IDLE
        rect = tuple(rect)
        if self.rect and rect != self.rect:
            self._publish([])  # 窗口挪了或改了大小：旧框先撤掉，不留在原来的位置
        needs, names, limited, prefer = want
        now = self._clock()
        t0 = time.perf_counter()
        offers = self.scanner.scan(self._grab_window(rect), rect[2], rect[3], names, self.parts_of, now, limited,
                                   prefer)
        cost = time.perf_counter() - t0
        if not offers:
            if now - self._last_seen > HOLD:
                self._publish([])
                self._last_offers = None
            return INTERVAL_IDLE
        self._last_seen = now
        skipped: list = []
        planned = shopscan.plan_marks(offers, needs, self.cat.cn, skipped)
        self._note(offers, planned, skipped, needs, rect, cost)
        x0, y0 = rect[0], rect[1]
        marks = [replace(m, rect=(m.rect[0] + x0, m.rect[1] + y0, m.rect[2], m.rect[3])) for m in planned]
        self._publish(marks, rect)
        return INTERVAL_OPEN

    def _note(self, offers: list, marks: list, skipped: list, needs: dict, rect: tuple, cost: float) -> None:
        """认出的商品、配件行、要画的框或者因为变暗没画的框变了时记日志，方便排查。"""
        cn = self.cat.cn
        key = (tuple((o.kind, o.name, tuple(r.name for r in o.rows)) for o in offers),
               tuple((m.kind, m.name, m.under) for m in marks), tuple((m.name, m.under) for m, _ in skipped))
        if key == self._last_offers:
            return
        self._last_offers = key
        cols = "、".join(cn(o.name) for o in offers if o.kind == "offer")
        lim = "、".join(cn(o.name) for o in offers if o.kind == "limited")
        rows = sum(len(o.rows) for o in offers)
        self.log(f"商店读屏：{cols}" + (f"；限时特惠 {lim}" if lim else "") +
                 f"（认出 {rows} 行配件，画面 {rect[2]}×{rect[3]}，用时 {cost * 1000:.0f} 毫秒）")
        detail = "；".join(f"{cn(o.name)}：{'、'.join(cn(r.name) for r in o.rows) or '无'}"
                           for o in offers if o.kind == "offer")
        self.log(f"  配件行 {detail}")

        def label(m):
            where = "（限时特惠）" if m.under == "限时特惠" else (f"（在{m.under}下面）" if m.under else "")
            return f"{'金' if m.kind == 'watch' else '青'} {m.cn}{where}"

        if marks:
            self.log(f"  画框 {len(marks)} 个：" + "、".join(label(m) for m in marks))
        else:
            want = "、".join(list(needs["watch"].values()) + [cn(n) for n in needs["part"]])
            self.log(f"  画框 0 个：商店里没有要找的东西（关注的和缺的：{want or '无'}）")
        if skipped:
            ref = shopscan.scene_tone(offers)
            self.log(f"  变暗没画 {len(skipped)} 个（这一屏正常亮度 {ref[0]:.2f}、鲜艳 {ref[1]:.2f}）：" + "、".join(
                f"{label(m)} 亮度 {h.lum:.2f} 鲜艳 {'-' if h.sat is None else f'{h.sat:.2f}'}" for m, h in skipped))
