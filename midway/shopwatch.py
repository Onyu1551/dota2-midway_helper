"""后台读屏：Dota 2 在前台时，每隔半秒到一秒截一次游戏画面的几块，
  - 有关注的物品时认出商店里的商品，算出要画的框；
  - 打开了「买装备时在商店里显示选取率」（默认开）且知道英雄时，同一帧里认出的主商品和限时特惠装备，
    查本英雄的通关局选取率，算出要摆的角标（没关注任何装备也照常工作，不另外截屏）；
  - 打开了「选纪念品时显示选取率」（默认开）且知道英雄时，认出纪念品选项（事件 NPC 对话框、商店限时特惠），
    算出要摆的选取率角标。没关注任何装备也照常工作。

只截屏、不读游戏内存。框和角标由悬浮窗（Tk 线程）去画，这里只给出结果：snapshot() / hint_snapshot() 返回屏幕坐标。
游戏窗口的客户区每次重新取：窗口化时拖动窗口、改大小都会马上跟着变（rect 记着这些结果是按哪个客户区算的）。
"""
from __future__ import annotations

import threading
import time
from dataclasses import replace

from . import overlay, screencap, shopscan

INTERVAL_OPEN = 0.5  # 认出商店或纪念品选项以后的截屏间隔（秒）
INTERVAL_IDLE = 1.0  # 什么都没认出时（全宽搜索另有 shopscan.FULL_EVERY 限制）
HOLD = 1.2  # 短暂认不出（比如鼠标悬停弹出的说明挡住了图标）时，框和角标保留这么久
BADGE_CONFIRM = 3  # 同一次选纪念品里，连续这么多次确定没有「新」标记（而且一次都没看到过）才记为已收集
BADGE_CONFIRM_SEC = 1.0  # 并且第一次到最后一次至少隔这么久（避开对话框渐显的那一下）
FOCUS_GRACE = 1.5  # 前台短暂不是 Dota（空 / 助手自己的窗口）时，这么久以内仍按刚才的游戏窗口读屏


class ShopWatcher:
    def __init__(self, cat, icons, log=print, grab_window=None, foreground=None, clock=time.time):
        self.cat = cat
        self.icons = icons
        self.log = log
        self.templates = shopscan.Templates(self._load_icon)
        self.scanner = shopscan.Scanner(self.templates)
        self.sv_templates = shopscan.Templates(self._load_souvenir)
        self.sv_scanner = shopscan.SouvenirScanner(self.sv_templates)
        self.parts_of = shopscan.parts_lookup(cat)
        # 测试时可以换掉：找前台的 Dota 窗口、按窗口取截图函数
        self._foreground = foreground or self._dota_window
        self._dota_hwnd = None  # 最近一次在前台的 Dota 窗口和时间（_dota_window 的焦点抖动宽限）
        self._dota_at = 0.0
        self._grab_window = grab_window or screencap.window_grabber
        self._clock = clock
        self.enabled = True  # 商店画框
        self.souvenir_enabled = True  # 纪念品选取率角标
        self.pick_enabled = True  # 商店装备选取率角标
        self._lock = threading.Lock()
        self._want: tuple | None = None  # (needs, 成品候选, 限时特惠候选, 关注的和缺的)
        self._want_key = None
        self._sv: dict | None = None  # 本英雄的纪念品候选和选取率
        self._npc: str | None = None  # 本英雄（查商店装备选取率用）
        self.marks: list[shopscan.Mark] = []  # 屏幕坐标
        self.hints: list[shopscan.Hint] = []  # 屏幕坐标
        self.rect: tuple | None = None  # 这些框和角标是按哪个游戏客户区 (x, y, 宽, 高) 算的
        self.version = 0
        self._last_seen = 0.0
        self._last_sv_seen = 0.0
        self._last_offers: tuple | None = None
        self._last_sv_key: tuple | None = None
        self._last_pick_key: tuple | None = None
        # 「新」感叹号：读屏确认没有标记的纪念品交给 souvenir_sink（run.py 设成 App.note_souvenirs）记进成就记录
        self.souvenir_sink = None
        self._badge_obs: dict[str, list] = {}  # 这次选纪念品里每件的 [没标记次数, 有标记次数, 第一次没标记的时间]
        self._badge_sent: set[str] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._err_logged = False

    # ---- 线程外调用 ----
    def update(self, adv: dict) -> None:
        """悬浮窗每次刷新建议时调用：记下关注的物品、它们缺的东西、商店里可能出现的物品，以及本英雄的纪念品池。"""
        hero = (adv.get("hero") or {}).get("id") or (adv.get("hero") or {}).get("npc")
        watch = tuple(e["name"] for e in adv.get("watch") or [])
        needs = shopscan.needs_from_advice(adv, expand=self.parts_of)
        ps = adv.get("pool_souvenirs") or {}
        pending = tuple(sorted({e["name"] for k in ("main", "flex") for e in ps.get(k) or [] if e.get("ach_new")}))
        key = (hero, watch, tuple(sorted(needs["watch"])), tuple(sorted((k, tuple(v)) for k, v in needs["part"].items())),
               pending)
        if key == self._want_key:
            return
        names = shopscan.candidate_names(self.cat, adv) if hero else []
        limited = [x["name"] for x in (adv.get("limited") or {}).get("items") or []]
        prefer = frozenset(needs["watch"]) | frozenset(needs["part"])
        sv = self._souvenir_pool(adv) if hero else None
        npc = (adv.get("hero") or {}).get("npc") if hero else None
        with self._lock:
            self._want_key = key
            self._want = (needs, names, limited, prefer)
            self._sv = sv
            self._npc = npc

    def _souvenir_pool(self, adv: dict) -> dict:
        """纪念品候选：本英雄的主池 + 补充池（通常二三十个，快、不容易认错）；没有这个英雄的池时用全部纪念品。"""
        npc = (adv.get("hero") or {}).get("npc")
        ps = adv.get("pool_souvenirs") or {}
        entries = (ps.get("main") or []) + (ps.get("flex") or [])
        items = self.cat.items
        names = list(dict.fromkeys(e["name"] for e in entries if (items.get(e["name"]) or {}).get("icon")))
        picks = {e["name"]: e.get("pick") for e in entries}
        fallback = not names
        if fallback:
            names = sorted(n for n, it in items.items() if it.get("kind") == "souvenir" and it.get("icon"))
        # 还没收集、选了能推进「收集所有纪念品」的（服务器端 _mark_achievement 标的 ach_new）
        pending = {e["name"] for e in entries if e.get("ach_new")}
        return {"npc": npc, "names": names, "picks": picks, "fallback": fallback, "pending": pending}

    def snapshot(self) -> tuple[int, list]:
        with self._lock:
            return self.version, list(self.marks)

    def hint_snapshot(self) -> tuple[int, list]:
        with self._lock:
            return self.version, list(self.hints)

    def stale(self, rect: tuple | None) -> bool:
        """有框或角标、但游戏客户区已经不是算它们时的那个了（窗口被拖动、改了大小、最小化）：先撤掉，等下一次读屏。"""
        with self._lock:
            return bool(self.marks or self.hints) and tuple(rect or ()) != tuple(self.rect or ())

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

    def _load_souvenir(self, name: str):
        icon = self._load_icon(name)
        return shopscan.souvenir_crop(*icon) if icon else None

    def _dota_window(self):
        """前台 Dota 窗口的客户区。焦点短暂离开（前台瞬间为空、Steam 通知、点了助手自己的悬浮面板）时，
        FOCUS_GRACE 秒内仍按刚才的游戏窗口算，框和角标不会撤掉又马上摆回来（看起来像窗口弹出又关闭）。"""
        kind = overlay.foreground_kind()
        now = self._clock()
        if kind == "dota":
            self._dota_hwnd, self._dota_at = overlay.foreground_window(), now
            hwnd = self._dota_hwnd
        elif kind in ("self", "none") and self._dota_hwnd and now - self._dota_at <= FOCUS_GRACE:
            hwnd = self._dota_hwnd
        else:
            hwnd = None
        return screencap.client_rect(hwnd) if hwnd else None

    def _publish(self, marks: list, rect: tuple | None = None, hints: list | None = None) -> None:
        hints = list(hints or [])
        with self._lock:
            rect = tuple(rect) if (marks or hints) and rect else None
            if marks != self.marks or hints != self.hints or rect != self.rect:
                self.marks, self.hints, self.rect = marks, hints, rect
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
        """截一次屏、认一次商店和纪念品选项，返回下次之前要等多久。"""
        with self._lock:
            want, sv, npc = self._want, self._sv, self._npc
        shop_on = bool(self.enabled and want and want[3] and want[1])  # 有关注的东西、知道英雄
        sv_on = bool(self.souvenir_enabled and sv and sv["names"])  # 知道英雄就行，不用关注装备
        pick_on = bool(self.pick_enabled and want and want[1] and npc)  # 同上：知道英雄就认商店、贴选取率
        if not (shop_on or sv_on or pick_on):
            self._publish([])
            self._sv_closed()
            self._picks_closed()
            return INTERVAL_IDLE
        rect = self._foreground()
        if not screencap.usable(rect):  # 不在前台、最小化，或者窗口化时被拖得太小
            self._publish([])
            self._sv_closed()
            self._picks_closed()
            return INTERVAL_IDLE
        rect = tuple(rect)
        if self.rect and rect != self.rect:
            self._publish([])  # 窗口挪了或改了大小：旧的先撤掉，不留在原来的位置
        now = self._clock()
        grab = self._grab_window(rect)
        W, H = rect[2], rect[3]
        t0 = time.perf_counter()
        offers = []
        if want and want[1]:  # 纪念品也可能是商店的限时特惠，所以只开了角标时也认商店
            needs, names, limited, prefer = want
            offers = self.scanner.scan(grab, W, H, names, self.parts_of, now, limited, prefer)
        found = []
        if sv_on:
            if offers:  # 商店开着：对话框不可能同时开着，只看限时特惠那一列
                s = self.scanner.scale or H / 1080.0
                found = self.sv_scanner.scan_limited(grab, s, offers, sv["names"], now)
            else:
                found = self.sv_scanner.scan_dialog(grab, W, H, sv["names"], now)
        cost = time.perf_counter() - t0
        x0, y0 = rect[0], rect[1]

        if offers:
            self._last_seen = now
            if shop_on:
                skipped: list = []
                planned = shopscan.plan_marks(offers, want[0], self.cat.cn, skipped)
                self._note(offers, planned, skipped, want[0], rect, cost)
                marks = [replace(m, rect=(m.rect[0] + x0, m.rect[1] + y0, m.rect[2], m.rect[3])) for m in planned]
            else:
                marks = []
            if pick_on:  # 同一帧认出的商品直接查选取率，不再截第二次
                no_data: list = []
                picks = shopscan.plan_shop_hints(offers, lambda n: self._item_pick(npc, n), self.cat.cn, (x0, y0),
                                                 marks, self.cat.kind, no_data)
                self._note_picks(picks, no_data)
            else:
                picks = []
        else:
            held = now - self._last_seen <= HOLD
            marks = self.marks if shop_on and held else []
            picks = [h for h in self.hints if h.basis == "win"] if pick_on and held else []
            if not marks:
                self._last_offers = None
            if not picks:
                self._picks_closed()
        if not pick_on:
            self._picks_closed()

        if found:
            self._last_sv_seen = now
            hints = shopscan.plan_hints(found, lambda n: self._pick(sv, n), self.cat.cn, (x0, y0))
            self._new_badges(found, hints, grab, sv, now)
            self._note_sv(hints, sv, rect, cost)
        else:
            hints = [h for h in self.hints if h.basis != "win"] if sv_on and now - self._last_sv_seen <= HOLD else []
            if not hints:
                self._sv_closed()
        self._publish(marks, rect, picks + hints)
        return INTERVAL_OPEN if (offers or found) else INTERVAL_IDLE

    def _pick(self, sv: dict, name: str) -> dict | None:
        p = sv["picks"].get(name)
        if p is None and getattr(self.cat, "meta", None):
            p = self.cat.meta.souvenir(sv["npc"], name)
        return p

    def _item_pick(self, npc: str | None, name: str) -> dict | None:
        meta = getattr(self.cat, "meta", None)
        return meta.item(npc, name) if meta else None

    def _picks_closed(self) -> None:
        if self._last_pick_key is not None:
            self._last_pick_key = None
            self.log("商店选取率：商店关了，角标撤下")

    def _note_picks(self, picks: list, no_data: list) -> None:
        """商店里贴了哪些选取率角标，变了才记一行（位置抖动不算）。"""
        key = tuple((h.where, h.name, h.pct, h.top) for h in picks)
        if key == self._last_pick_key:
            return
        self._last_pick_key = key
        cn = self.cat.cn

        def one(h):
            return f"{h.cn} {shopscan.hint_text(h)}" + ("（框外）" if h.frame else "")

        main = "、".join(one(h) for h in picks if h.where == "offer") or "无"
        lim = "、".join(one(h) for h in picks if h.where == "limited")
        skip = "、".join(dict.fromkeys(cn(n) for n in no_data))
        self.log(f"商店选取率：{main}" + (f"；限时特惠 {lim}" if lim else "") +
                 (f"（没有选取率记录、不贴：{skip}）" if skip else ""))

    def _new_badges(self, found: list, hints: list, grab, sv: dict, now: float) -> None:
        """认出纪念品以后，逐个看图标右上角的「新」感叹号（shopscan.new_badge），结果写进角标（is_new、ach），
        并把多次确认没有标记的交给 souvenir_sink。只在认出了纪念品选项（对话框 / 商店限时特惠）时才看，
        不在选纪念品界面时不会误判。"""
        pending = sv.get("pending") or set()
        for hit, h in zip(found, hints):
            x, y, w, hh = shopscan.new_badge_region(hit.box, hit.where)
            img = grab(x, y, w, hh)
            st = shopscan.new_badge(img, hit.box, hit.where) if img is not None else None
            h.is_new = st
            h.ach = hit.name in pending
            self._observe_badge(hit.name, st, now)

    def _observe_badge(self, name: str, st: bool | None, now: float) -> None:
        if st is None:
            return
        o = self._badge_obs.setdefault(name, [0, 0, now])
        if st:
            o[1] += 1
            return
        if o[0] == 0:
            o[2] = now
        o[0] += 1
        if (o[0] >= BADGE_CONFIRM and o[1] == 0 and now - o[2] >= BADGE_CONFIRM_SEC
                and name not in self._badge_sent and self.souvenir_sink):
            self._badge_sent.add(name)
            try:
                self.souvenir_sink([name])
            except Exception as e:  # noqa: BLE001 - 记录失败不能影响读屏
                self.log(f"记录纪念品收集失败：{e!r}")

    def _sv_closed(self) -> None:
        self._badge_obs.clear()  # 下一次选纪念品重新数
        if self._last_sv_key is not None:
            self._last_sv_key = None
            self.log("纪念品选择：界面关了，角标撤下")

    def _note_sv(self, hints: list, sv: dict, rect: tuple, cost: float) -> None:
        """认出的纪念品选项变了时记一行：哪些、各自的选取率、在哪、画面多大、用时多少。"""
        key = tuple((h.where, h.name, round(h.rect[0]), round(h.rect[1])) for h in hints)
        names = tuple((h.where, h.name) for h in hints)
        if self._last_sv_key is not None and names == tuple(k[:2] for k in self._last_sv_key):
            self._last_sv_key = key  # 只是位置抖了一下（鼠标悬停放大）：不重复记
            return
        self._last_sv_key = key
        where = "商店限时特惠里的纪念品" if hints and hints[0].where == "shop" else "纪念品选择"
        detail = "、".join(f"{h.cn} {shopscan.hint_text(h, star=False)}" for h in hints)
        pool = "全部纪念品（没有这个英雄的纪念品池）" if sv.get("fallback") else f"本英雄 {len(sv['names'])} 个纪念品"
        self.log(f"{where}：认出 {len(hints)} 个（{detail}）")
        self.log(f"  候选 {pool}；画面 {rect[2]}×{rect[3]}，图标 {round(hints[0].rect[2])} 像素，"
                 f"用时 {cost * 1000:.0f} 毫秒")
        badge = {True: [], False: [], None: []}
        for h in hints:
            badge[h.is_new].append(h.cn)
        if badge[True] or badge[False]:
            self.log("  「新」标记：" + "；".join(f"{k} {'、'.join(v)}" for k, v in
                                               (("有（之前没获得过）", badge[True]), ("没有（已收集过）", badge[False]),
                                                ("看不清", badge[None])) if v))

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
