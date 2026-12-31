"""本地 HTTP 服务：接收 GSI 推送 (/gsi)、提供网页界面与实时建议 (SSE)。仅标准库。"""
from __future__ import annotations

import hmac
import ipaddress
import json
import os
import queue
import socket
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import advisor, config, diagnose, gsi, itemsearch, overlay, paths, tujian
from .progress import Progress
from .watchlist import Watchlist

GSI_STALE_SEC = 15
DIAG_INTERVAL = 10  # 还没收到游戏数据时，每隔几秒查一次原因
DISPLAY_INTERVAL = 10  # 每隔几秒重新看一次 Dota 2 的显示模式（玩家可能在游戏里改了）
BAD_TOKEN_NOTE_SEC = 60
MAX_GSI_BODY = 2 * 1024 * 1024
MAX_API_BODY = 64 * 1024
# 改成就记录的接口：/api/progress 的类型写在请求体 type 里；后面几个由路径决定类型
PROGRESS_ROUTES = {"/api/progress": None, "/api/progress/souvenir": "souvenir", "/api/progress/hero": "hero"}
POST_GAME = "DOTA_GAMERULES_STATE_POST_GAME"
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8",
                 ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}


class App:
    def __init__(self, catalog: advisor.Catalog, token: str, meta: dict | None = None, log=print,
                 progress: Progress | None = None, watchlist: Watchlist | None = None,
                 cfg: dict | None = None, save_cfg=None):
        self.cat = catalog
        self.token = token
        self.meta = meta or {}
        self.log = log
        self.progress = progress
        self.watchlist = watchlist
        # 本地配置：悬浮窗（Tk 线程）和详情页设置（HTTP 线程）都会改，统一经 update_config 加锁读改写
        self.cfg = cfg if cfg is not None else {}
        self._save_cfg = save_cfg
        self.cfg_lock = threading.Lock()
        self.hotkeys: dict = {}  # 悬浮窗注册的快捷键及是否成功，详情页显示用
        self.lock = threading.Lock()
        self.gsi_state: dict | None = None
        self.gsi_raw: dict | None = None
        self.gsi_at = 0.0
        self.gsi_count = 0
        self.manual = {"enabled": False, "hero": None, "gold": None, "items": []}
        self.subscribers: list[queue.Queue] = []
        self.version = 0  # 每次数据变化 +1，悬浮图标据此判断是否要刷新
        self._last_sent = ""
        self._raw_saved_at = 0.0
        self._last_shape = None
        self.launch = []
        self.display_mode: str | None = None  # borderless / windowed / fullscreen（overlay.DISPLAY_NAMES）
        self.display_detect = None  # 由 run.py 设成 overlay.display_mode；测试里不设，免得读到真实的游戏窗口
        self._display_at = 0.0
        self.allow_lan = False  # --lan 时允许用局域网 IP 访问
        self.icons = None  # IconStore，由 run.py 设置
        self.shop_watch = None  # 商店读屏（shopwatch.ShopWatcher），开悬浮窗时由 run.py 设置
        self.shuffle_watch = None  # 神秘洗牌读屏追踪（shuffle.ShuffleWatcher），开悬浮窗时由 run.py 设置
        # 收不到游戏数据时的诊断。由 run.py 打开；测试里默认关闭，免得读到真实的游戏进程、往游戏目录里写文件
        self.diag_enabled = False
        self.auto_fix_cfg = False  # 正在运行的游戏装在别处时，把 GSI 配置也写进那个目录
        self.dota_dir: str | None = None  # 助手写入 GSI 配置的 Dota 2 目录
        self.gsi_port: int | None = None
        self.gsi_diag: dict | None = None
        self._diag_at = 0.0
        self._diag_lock = threading.Lock()
        self._diag_err_logged = False
        self.bad_token_at = 0.0  # 最近一次收到令牌不对的推送：游戏在用旧的 GSI 配置
        self.stats_updater = None  # 选取率参考热更新（metastats.Updater），由 run.py 设置；测试里不设，不联网
        self.tujian_updater = None  # 图鉴后台 / 一键更新（tujian.Updater），由 run.py 设置；测试里不设，不联网

    # ---- 图鉴热更新 ----
    def reload_tujian(self, tj: dict | None) -> None:
        """换上新下载的图鉴（后台线程或 HTTP 线程调用）：强化建议、英雄池马上用新数据，不用重启。"""
        with self.lock:
            self.cat.set_tujian(tj)
            self.meta["tujian_built"] = tj.get("built") if tj else None
            self.meta["tujian_origin"] = tj.get("origin") if tj else None
            self.version += 1
        self.broadcast(force=True)

    def tujian_status(self) -> dict:
        tj = self.cat.tujian or {}
        origin = tj.get("origin") if tj else None
        return {"built": tj.get("built") or None, "origin": origin,
                "label": tujian.ORIGIN_LABELS.get(origin, "本地") if tj else "缺失",
                "updater": self.tujian_updater is not None}

    def update_tujian(self) -> dict:
        """手动更新图鉴（详情页按钮 / POST /api/update-tujian）：同步下载，写进 data/tujian.json，有变化就热替换。"""
        if self.tujian_updater is None:
            st = self.tujian_status()
            return {"ok": False, "updated": False, "busy": False, "built": st["built"], "origin": st["origin"],
                    "message": "这次运行没有打开图鉴在线更新"}
        return self.tujian_updater.check()

    # ---- 选取率参考热更新 ----
    def reload_meta(self, ms) -> None:
        """换上新的选取率参考数据（后台线程或 HTTP 线程调用）：建议缓存失效，悬浮窗、详情页和商店角标马上用新数据。"""
        with self.lock:
            self.cat.set_meta(ms)
            self.version += 1
        self.broadcast(force=True)

    def update_stats(self) -> dict:
        """手动更新选取率参考（详情页按钮 / POST /api/update-stats）：同步下载，有变化就热替换。"""
        if self.stats_updater is None:
            ms = self.cat.meta
            return {"ok": False, "updated": False, "date": ms.date() if ms else None, "source": None,
                    "message": "这次运行没有打开选取率在线更新"}
        return self.stats_updater.check(force=True)

    # ---- 状态 ----
    def on_gsi(self, payload: dict) -> None:
        state = gsi.parse(payload)
        first = self.gsi_count == 0
        with self.lock:
            self.gsi_state, self.gsi_raw = state, payload
            self.gsi_at = time.time()
            self.gsi_count += 1
            self.version += 1
        if first:
            self.log(f"已收到第一份 GSI 数据：地图={state['map'].get('name')} 自定义模式={state['map'].get('customgamename')}"
                     f" 英雄={state['hero_name']} 物品数={len(state['items'])}")
            if self.launch and not any(x.get("has_flag") for x in self.launch):
                self.log(f"（游戏数据已经收到了，说明 {gsi.LAUNCH_FLAG} 生效了。前面说 Steam 设置里没找到它，"
                         "多半是设置文件还没更新，不用管那条提示。）")
        if self.progress:
            bag = [it["name"] for it in state["items"] if it.get("loc") in advisor.BAG_LOCS]
            self.progress.observe(payload, bag)
        self._record(payload, state)
        self.broadcast()

    # ---- 收不到游戏数据时的诊断 ----
    def note_bad_token(self) -> None:
        """收到了令牌不对的推送：游戏开着，但加载的是旧的 GSI 配置（比如换了助手的文件夹、令牌变了）。"""
        first = not self.bad_token_at
        self.bad_token_at = time.time()
        if first and not self.gsi_count:
            self.log("收到了游戏发来的数据，但令牌对不上：游戏用的还是旧的 GSI 配置，重启一次 Dota 2 就好。")
            with self.lock:
                self.version += 1
            self.broadcast(force=True)

    def run_diagnosis(self, force: bool = False) -> dict | None:
        """还没收到过游戏数据时查原因：看正在运行的 Dota 2 的启动参数、安装目录和启动时间。
        在 ticker 线程里每 DIAG_INTERVAL 秒跑一次；结果放在 gsi_diag，advice() 里显示。"""
        if not self.diag_enabled or self.gsi_count:
            return None
        if not self._diag_lock.acquire(blocking=False):
            return self.gsi_diag
        try:
            now = time.time()
            if not force and now - self._diag_at < DIAG_INTERVAL:
                return self.gsi_diag
            self._diag_at = now
            procs = diagnose.processes()
            launch = gsi.launch_options(diagnose.steam_configs(procs))
            expected = gsi.cfg_text(self.gsi_port, self.token) if self.gsi_port else None

            def cfg_of(root):
                return diagnose.cfg_info(root, expected) if expected else None

            res = diagnose.diagnose(procs, launch, self.dota_dir, cfg_of, now)
            if res["install_to"] and self.auto_fix_cfg and self.gsi_port:
                target = res["install_to"]
                try:
                    path, _ = gsi.install_cfg(self.gsi_port, self.token, target)
                except OSError as e:
                    self.log(f"往 {target} 写 GSI 配置失败：{e}")
                else:
                    self.log(f"正在运行的 Dota 2 装在 {target}，已把 GSI 配置写到 {path}，重启 Dota 2 后生效。")
                    if res["state"] == "other_install":
                        self.log(f"  物品数据还是从 {self.dota_dir} 读的；如果那是旧的残留文件，可以删掉它，"
                                 "或者设置环境变量 DOTA_DIR 指向正在用的游戏目录。")
                    res = diagnose.diagnose(procs, launch, self.dota_dir, cfg_of, now)
                    res["notes"].append(f"已经把 GSI 配置写进了正在运行的游戏目录「{target}」。")
            self.launch = launch
            old, self.gsi_diag = self.gsi_diag, res
            if old is None or old["notes"] != res["notes"]:
                if old is None or old["state"] != res["state"]:
                    self.log("连接诊断：" + " ".join(res["notes"]))
                with self.lock:
                    self.version += 1
                self.broadcast(force=True)
            return res
        finally:
            self._diag_lock.release()

    def refresh_display_mode(self, force: bool = False) -> str | None:
        """重新看一次显示模式（无边框窗口、窗口化都正常；只有独占全屏要提示），变了就推送。"""
        now = time.time()
        if not self.display_detect or (not force and now - self._display_at < DISPLAY_INTERVAL):
            return self.display_mode
        self._display_at = now
        mode = self.display_detect()
        if mode and mode != self.display_mode:
            old, self.display_mode = self.display_mode, mode
            if old:
                self.log(f"Dota 2 显示模式变成了「{overlay.DISPLAY_NAMES.get(mode, mode)}」。")
            with self.lock:
                self.version += 1
            self.broadcast(force=True)
        return self.display_mode

    # ---- 本地配置 / 关注 / 设置 ----
    def update_config(self, section: str, **kw) -> dict:
        """加锁读改写 cfg[section] 并保存，返回更新后的该段配置。"""
        with self.cfg_lock:
            sec = dict(self.cfg.get(section) or {})
            sec.update(kw)
            self.cfg[section] = sec
            if self._save_cfg:
                try:
                    self._save_cfg(self.cfg)
                except OSError as e:
                    self.log(f"保存配置失败：{e}")
            return dict(sec)

    def floater_settings(self) -> dict:
        with self.cfg_lock:
            f = dict(self.cfg.get("floater") or {})
        return {"only_with_dota": bool(f.get("only_with_dota")), "click_through": bool(f.get("click_through")),
                # 商店画框、纪念品选取率角标、商店装备选取率角标默认打开，三个开关互不影响；
                # 没有悬浮窗（--no-float）或不是 Windows 时不可用
                "shop_marks": config.floater_flag(f, "shop_marks"),
                "souvenir_hints": config.floater_flag(f, "souvenir_hints"),
                "shop_pick_hints": config.floater_flag(f, "shop_pick_hints"),
                "shuffle_auto": config.floater_flag(f, "shuffle_auto"),
                # 悬浮窗大小（倍率，乘在系统 DPI 缩放上），悬浮窗每 0.25 秒看一次，改了立即生效
                "float_scale": config.float_scale(f),
                # 悬浮面板、数值卡片和圆标的不透明度（40%~100%），商店框和角标不受影响
                "float_opacity": config.float_opacity(f),
                "shop_marks_available": self.shop_watch is not None,
                "shuffle_available": self.shuffle_watch is not None}

    def set_settings(self, data: dict) -> dict:
        changes = {k: bool(data[k]) for k in ("only_with_dota", "click_through", "shop_marks", "souvenir_hints",
                                              "shop_pick_hints", "shuffle_auto") if k in data}
        if "float_scale" in data:
            scale = config.clamp_float_scale(data["float_scale"])
            if scale is None:
                return {"ok": False, "error": "悬浮窗大小要是数字"}
            changes["float_scale"] = scale  # 超出 80%~150% 的按边界保存
        if "float_opacity" in data:
            opacity = config.clamp_float_opacity(data["float_opacity"])
            if opacity is None:
                return {"ok": False, "error": "悬浮窗不透明度要是数字"}
            changes["float_opacity"] = opacity  # 超出 40%~100% 的按边界保存
        if not changes:
            return {"ok": False, "error": "没有可改的设置"}
        self.update_config("floater", **changes)
        with self.lock:
            self.version += 1
        self.broadcast()
        return {"ok": True, "settings": self.floater_settings()}

    def set_watch(self, data: dict) -> dict:
        if not self.watchlist:
            return {"ok": False, "error": "关注功能不可用"}
        hero = self.cat.hero(str(data.get("hero") or "")) if data.get("hero") else None
        item = str(data.get("item") or "")
        if not hero:
            return {"ok": False, "error": "先进入游戏或在手动模式里选英雄"}
        if item not in self.cat.items:
            return {"ok": False, "error": "没有这个物品"}
        if not self.watchlist.set(hero["id"], item, bool(data.get("value"))):
            return {"ok": False, "error": "保存失败"}
        with self.lock:
            self.version += 1
        self.broadcast()
        return {"ok": True, "watch": self.watchlist.get(hero["id"])}

    def apply_watch_batch(self, hero: str | None, items, replace: bool = False) -> dict:
        """一键收藏一整套装备（高难通关路线的「全加收藏」「仅看这套」，悬浮面板的「全收藏」）。
        hero：英雄 id / npc，不给时用当前英雄；items：物品名列表，不认识的跳过（最多 6 件）；
        replace=False：只追加还没收藏的；replace=True：把这个英雄的收藏换成这套。
        保存后刷新建议、悬浮面板和详情页，并马上把新的关注交给商店读屏（游戏商店里的金框跟着变）。"""
        if not self.watchlist:
            return {"ok": False, "error": "关注功能不可用"}
        if not hero:
            _, state = self._current_state()
            hero = state.get("hero_name")
        h = self.cat.hero(str(hero)) if hero else None
        if not h:
            return {"ok": False, "error": "先进入游戏或在手动模式里选英雄"}
        raw = items if isinstance(items, (list, tuple)) else []
        names = list(dict.fromkeys(x for x in raw if isinstance(x, str) and x in self.cat.items))[:6]
        if not names:
            return {"ok": False, "error": "这套构筑里没有能收藏的装备"}
        before = set(self.watchlist.get(h["id"]))
        if not self.watchlist.set_many(h["id"], names, replace=bool(replace)):
            return {"ok": False, "error": "保存失败"}
        watch = self.watchlist.get(h["id"])
        with self.lock:
            self.version += 1
        if self.shop_watch is not None:
            try:
                self.shop_watch.update(self.advice())
            except Exception as e:  # noqa: BLE001 - 读屏刷新出错不影响收藏本身
                self.log(f"刷新商店读屏出错：{e!r}")
        self.broadcast()
        return {"ok": True, "hero": h["id"], "watch": watch, "added": [x for x in names if x not in before],
                "replace": bool(replace)}

    def toggle_watch(self, item: str) -> bool | None:
        """悬浮面板右键物品名时调用：切换当前英雄对它的关注。返回切换后的状态，没有英雄时返回 None。"""
        _, state = self._current_state()
        hero = self.cat.hero(state.get("hero_name"))
        if not hero or not self.watchlist or item not in self.cat.items:
            return None
        on = item not in self.watchlist.get(hero["id"])
        if not self.watchlist.set(hero["id"], item, on):
            return None
        with self.lock:
            self.version += 1
        self.broadcast()
        return on

    def set_progress(self, data: dict) -> dict:
        if not self.progress:
            return {"ok": False, "error": "没有成就数据"}
        kind, key, value = data.get("type"), str(data.get("id") or ""), bool(data.get("value"))
        if kind == "antique":
            ok = self.progress.set_antique(key, value)
        elif kind == "souvenir":
            ok = self.progress.set_souvenir(key, value)
        elif kind == "hero":
            if key in ("current", ""):  # 「标记本局英雄已通木偶王+」：用当前英雄
                key = (self._current_state()[1] or {}).get("hero_name") or ""
            ok = self.progress.set_hero(key, value)
        elif kind == "achievement":
            ok = self.progress.set_done(key, value)
        else:
            ok = False
        if ok:
            with self.lock:
                self.version += 1
            self.broadcast()
        return {"ok": ok}

    def note_souvenirs(self, names) -> list[str]:
        """商店读屏线程确认这些纪念品游戏里已经收集过（图标右上角没有「新」感叹号）：只增不减地记进成就记录。"""
        if not self.progress:
            return []
        new = self.progress.note_souvenirs(list(names))
        if new:
            with self.lock:
                self.version += 1
            self.broadcast()
        return new

    # ---- 诊断记录（logs/）----
    def _record(self, payload: dict, state: dict) -> None:
        """保存最近的原始数据，并在数据「形态」变化时记一行日志，便于确认 GSI 在迷乱奇境里给了哪些字段。"""
        clean = {k: v for k, v in payload.items() if k != "auth"}  # 不把令牌写进日志
        shape = (tuple(sorted(k for k in clean if k not in ("previously", "added"))),
                 state["map"].get("name"), state["map"].get("customgamename"), state["hero_name"],
                 len(state["items"]) > 0)
        try:
            os.makedirs(paths.LOG_DIR, exist_ok=True)
            if shape != self._last_shape:
                self._last_shape = shape
                line = (f"{time.strftime('%Y-%m-%d %H:%M:%S')} 字段={','.join(shape[0])} 地图={shape[1]} "
                        f"自定义模式={shape[2]} 英雄={shape[3]} 物品数={len(state['items'])} 金钱={state['gold']}\n")
                log_path = os.path.join(paths.LOG_DIR, "gsi_events.log")
                if os.path.isfile(log_path) and os.path.getsize(log_path) > 256 * 1024:
                    os.replace(log_path, log_path + ".old")
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(line)
            now = time.time()
            if now - self._raw_saved_at < 5:
                return
            self._raw_saved_at = now
            self._write_json("last_gsi.json", clean)
            if state["hero_name"] or state["items"]:
                self._write_json("last_gsi_ingame.json", clean)
        except OSError:
            pass

    @staticmethod
    def _write_json(name: str, obj) -> None:
        with open(os.path.join(paths.LOG_DIR, name), "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)

    def set_manual(self, data: dict) -> dict:
        items = [str(x) for x in (data.get("items") or []) if isinstance(x, str)][:60]
        unknown = [x for x in items if x not in self.cat.items]
        hero = data.get("hero") or None
        gold = data.get("gold")
        try:
            gold = None if gold in (None, "") else max(0, int(gold))
        except (TypeError, ValueError):
            gold = None
        with self.lock:
            self.manual = {"enabled": bool(data.get("enabled")), "hero": hero, "gold": gold,
                           "items": [x for x in items if x in self.cat.items]}
            self.version += 1
        self.broadcast()
        return {"ok": True, "unknown": unknown}

    def _current_state(self) -> tuple[str, dict]:
        with self.lock:
            if self.manual["enabled"]:
                m = self.manual
                hero = self.cat.hero(m["hero"])
                return "manual", {
                    "hero_name": hero["npc"] if hero else m["hero"], "hero_level": None, "gold": m["gold"],
                    "items": [{"name": n, "loc": "inventory", "slot": f"m{i}"} for i, n in enumerate(m["items"])],
                    "abilities": [],
                }
            return "gsi", dict(self.gsi_state) if self.gsi_state else {"items": [], "abilities": []}

    def advice(self) -> dict:
        mode, state = self._current_state()
        hero = self.cat.hero(state.get("hero_name"))
        watch = self.watchlist.get(hero["id"]) if (hero and self.watchlist) else []
        out = advisor.analyze(self.cat, state, watch)
        age = time.time() - self.gsi_at if self.gsi_at else None
        notes = []
        if mode == "gsi":
            if not self.gsi_count:
                if self.bad_token_at and time.time() - self.bad_token_at < BAD_TOKEN_NOTE_SEC:
                    notes.append(diagnose.HEAD + "游戏在发数据，但用的是旧的 GSI 配置（令牌对不上），重启一次 Dota 2 就好。")
                elif self.gsi_diag:
                    notes.extend(self.gsi_diag["notes"])
                else:
                    notes.append(diagnose.HEAD + f"请确认 Steam 启动选项含 {gsi.LAUNCH_FLAG}，且添加配置后已重启 Dota 2。")
                    notes.extend(gsi.launch_hints(self.launch))
            elif age is not None and age > GSI_STALE_SEC:
                notes.append(f"已 {int(age)} 秒没收到游戏数据（游戏可能已关闭或在主菜单）。")
            elif not state.get("hero_name"):
                notes.append("已连上游戏，但当前没有英雄数据（主菜单 / 选英雄阶段 / 观战时属正常）。")
        display_note = overlay.display_note(self.display_mode)  # 无边框窗口、窗口化都支持，只有独占全屏提示
        if display_note:
            notes.append(display_note)
        if not self.cat.tujian:
            notes.append("缺少图鉴数据：强化建议不可用" + ("" if self.cat.heroes else "，古董按全部列出")
                         + f"（{tujian.update_hint()}；联网后助手也会在后台自动重试）。")
        if out["hero"] and not out["hero"]["known_pool"] and self.cat.heroes:
            notes.append("没有这个英雄的商店池数据，古董按全部列出。")
        out["status"] = {
            "mode": mode,
            "gsi_count": self.gsi_count,
            "gsi_age": None if age is None else round(age, 1),
            "connected": age is not None and age <= GSI_STALE_SEC,
            "map": (self.gsi_state or {}).get("map", {}),
            "notes": notes,
            "meta": self.meta,
            "tujian": self.tujian_status(),
        }
        out["status"]["display_mode"] = self.display_mode
        out["manual"] = self.manual
        out["settings"] = dict(self.floater_settings(), hotkeys=dict(self.hotkeys))
        if self.progress:
            self._mark_achievement(out)
        return out

    def _mark_achievement(self, out: dict) -> None:
        """附上成就进度，并给「做出来能让古董成就 +1」的条目打标记。
        注意：analyze 返回的嵌套列表来自缓存，修改前要先复制。"""
        summary = self.progress.summary()
        out["progress"] = summary
        # 本局英雄在「全英雄木偶王+」里的状态。GSI 不给难度，所以只提示、给一键确认，绝不自动勾选；
        # 对局结束（POST_GAME）时 post_game = True，详情页把确认按钮放得更显眼
        npc = (out.get("hero") or {}).get("npc")
        cur = self.progress.hero_status(npc) if npc else None
        if cur:
            gs = ((self.gsi_state or {}).get("map") or {}).get("game_state") if out.get("status", {}).get("mode") != "manual" \
                else None
            cur["post_game"] = gs == POST_GAME
        summary["heroes"]["current"] = cur
        if cur and out.get("hero"):
            out["hero"] = dict(out["hero"], puppet=cur)
        anti = summary["antiques"]
        pending = set() if anti["complete"] else {it["name"] for it in anti["items"] if not it["crafted"]}
        for key in ("craftable", "ready", "near", "watch", "pool_antiques"):
            out[key] = [dict(e, ach_new=e["name"] in pending and not e.get("owned")) for e in out.get(key, [])]
        out["shopping"] = [dict(s, completes=[dict(t, ach_new=t["name"] in pending) for t in s.get("completes", [])])
                           for s in out.get("shopping", [])]
        # 本英雄纪念品池：还没收集、选了能推进「收集所有纪念品」的标 ach_new（读屏线程据此判断要不要盯「新」标记）
        sv = summary.get("souvenirs") or {}
        sv_pending = set() if sv.get("complete") else {it["name"] for it in sv.get("items") or []
                                                       if not it["collected"]}
        ps = out.get("pool_souvenirs")
        if isinstance(ps, dict):
            out["pool_souvenirs"] = {k: [dict(e, ach_new=e.get("name") in sv_pending) for e in v]
                                     if isinstance(v, list) else v for k, v in ps.items()}

    # ---- 推送 ----
    def broadcast(self, force: bool = False) -> None:
        if not self.subscribers:
            return
        try:
            adv = self.advice()
        except Exception as e:  # noqa: BLE001 - 建议计算出错不能拖垮服务
            self.log(f"计算建议出错：{e!r}")
            return
        # 只有「距上次收到数据的秒数」变化时不重复推送（网页端自己计时）
        age = adv["status"].pop("gsi_age")
        sig = json.dumps(adv, ensure_ascii=False, sort_keys=True)
        if not force and sig == self._last_sent:
            return
        self._last_sent = sig
        adv["status"]["gsi_age"] = age
        data = json.dumps(adv, ensure_ascii=False)
        for q in list(self.subscribers):
            try:
                q.put_nowait(data)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(data)
                except (queue.Empty, queue.Full):
                    pass

    def ticker(self, stop: threading.Event) -> None:
        last_conn = None
        while not stop.wait(3):
            conn = bool(self.gsi_at) and time.time() - self.gsi_at <= GSI_STALE_SEC
            if conn != last_conn:
                last_conn = conn
                self.broadcast(force=True)
            try:
                self.refresh_display_mode()
            except Exception:  # noqa: BLE001 - 看不出显示模式时沿用上次的结果
                pass
            try:
                self.run_diagnosis()
            except Exception as e:  # noqa: BLE001 - 诊断出错不能影响服务
                if not self._diag_err_logged:
                    self._diag_err_logged = True
                    self.log(f"连接诊断出错：{e!r}")

    def catalog_payload(self) -> dict:
        items = []
        for n, it in self.cat.items.items():
            kind = it.get("kind")
            if kind not in ("item", "antique", "recipe", "souvenir") or not (it.get("cn") or it.get("en")):
                continue
            if kind in ("item", "antique") and not (it.get("cost", 0) > 0 or it.get("recipes")):
                continue
            if kind == "souvenir" and not it.get("stats"):
                continue
            items.append({
                "name": n, "cn": self.cat.cn(n), "en": it.get("en", ""), "cost": self.cat.price(n), "kind": kind,
                "icon": bool(it.get("icon")), "stats": it.get("stats"), "shop_only": self.cat.shop_only(n),
                "recipes": [{"parts": [p.rstrip("*") for p in r["parts"]], "scroll": r["scroll"]}
                            for r in it.get("recipes", [])],
            })
        items.sort(key=lambda x: (x["kind"] != "antique", x["kind"] in ("recipe", "souvenir"), x["cost"]))
        heroes = [{"id": h["id"], "npc": h["npc"], "cn": h["cn"], "en": h["en"]} for h in self.cat.heroes.values()]
        return {"items": items, "heroes": heroes, "aug_tiers": self.cat.aug_tiers, "shop": self.cat.shop,
                "pool_source": self.cat.pool_source,
                # 「商店选装」搜索：和悬浮面板共用同一份别名表和「其他装备」上限（midway/itemsearch.py）
                "search": {"aliases": itemsearch.ALIASES, "other_limit": itemsearch.OTHER_LIMIT}}


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "MidwayHelper/0.1"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # 关闭默认访问日志
            pass

        # ---- 工具 ----
        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None, cache: str = "no-store"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj, code: int = 200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), CONTENT_TYPES[".json"])

        def _body(self, limit: int):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            if n <= 0 or n > limit:
                self.close_connection = True
                return None
            raw = self.rfile.read(n)
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return None

        def _is_local(self) -> bool:
            return self.client_address[0] in ("127.0.0.1", "::1")

        def _host_ok(self) -> bool:
            """只接受用 IP 或 localhost 访问，挡住借域名指向本机的网页（DNS 重绑定）。"""
            host = (self.headers.get("Host") or "").strip().lower()
            if host.startswith("["):
                name = host[1:host.find("]")] if "]" in host else ""
            else:
                name = host.rsplit(":", 1)[0]
            if name in ("127.0.0.1", "localhost", "::1"):
                return True
            if app.allow_lan:
                try:
                    ipaddress.ip_address(name)
                    return True
                except ValueError:
                    return False
            return False

        # ---- 路由 ----
        def do_POST(self):
            path = urlparse(self.path).path
            if path == "/gsi":
                payload = self._body(MAX_GSI_BODY)
                if not isinstance(payload, dict):
                    return self._json({"error": "bad payload"}, 400)
                token = str((payload.get("auth") or {}).get("token") or "")
                if not hmac.compare_digest(token, app.token):
                    app.note_bad_token()
                    return self._json({"error": "bad token"}, 403)
                app.on_gsi(payload)
                return self._json({"ok": True})
            if not self._host_ok():
                return self._json({"error": "bad host"}, 403)
            # 要求 JSON 请求头：别的网站用表单或纯文本跨站提交改不了本地数据
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                return self._json({"error": "需要 Content-Type: application/json"}, 415)
            if path in PROGRESS_ROUTES:
                data = self._body(MAX_API_BODY)
                if not isinstance(data, dict):
                    return self._json({"error": "bad request"}, 400)
                if PROGRESS_ROUTES[path]:  # /api/progress/souvenir 等：类型由路径决定
                    data = dict(data, type=PROGRESS_ROUTES[path])
                return self._json(app.set_progress(data))
            if path in ("/api/manual", "/api/watch", "/api/settings"):
                if path == "/api/settings" and not self._is_local():  # 悬浮窗设置只允许本机改
                    return self._json({"error": "only local"}, 403)
                data = self._body(MAX_API_BODY)
                if not isinstance(data, dict):
                    return self._json({"error": "bad request"}, 400)
                handler = {"/api/manual": app.set_manual, "/api/watch": app.set_watch,
                           "/api/settings": app.set_settings}[path]
                return self._json(handler(data))
            if path == "/api/topmost":
                if not self._is_local():
                    return self._json({"error": "only local"}, 403)
                data = self._body(MAX_API_BODY) or {}
                return self._json({"ok": True, "windows": overlay.set_topmost(bool(data.get("on", True)))})
            if path == "/api/update-stats":  # 要联网下载、写 data/，只允许本机触发
                if not self._is_local():
                    return self._json({"ok": False, "error": "only local", "message": "只能在运行助手的电脑上更新"}, 403)
                self._body(MAX_API_BODY)  # 读掉请求体（可以是空的 {}）
                return self._json(app.update_stats())
            if path == "/api/update-tujian":  # 同上：要联网下载、写 data/tujian.json，只允许本机触发
                if not self._is_local():
                    self.close_connection = True  # 请求体没读，不再复用这个连接
                    return self._json({"ok": False, "error": "only local", "message": "只能在运行助手的电脑上更新"}, 403)
                self._body(MAX_API_BODY)  # 读掉请求体（可以是空的 {}）
                return self._json(app.update_tujian())
            if path == "/api/watch-batch":  # 一键收藏一整套：改写整份关注列表，只允许本机
                data = self._local_post()
                if data is None:
                    return None
                res = app.apply_watch_batch(data.get("hero"), data.get("items"), bool(data.get("replace")))
                if res.get("ok"):
                    res["state"] = app.advice()
                return self._json(res)
            return self._json({"error": "not found"}, 404)

        def _local_post(self) -> dict | None:
            """本机受保护的 POST 接口：Host 和 Content-Type 前面已经查过，这里再要求请求来自本机、请求体是 JSON 对象。
            不合格时直接回 403 / 400 并返回 None。"""
            if not self._is_local():
                self.close_connection = True  # 请求体没读，不再复用这个连接
                self._json({"ok": False, "error": "only local", "message": "只能在运行助手的电脑上操作"}, 403)
                return None
            data = self._body(MAX_API_BODY)
            if not isinstance(data, dict):
                self._json({"ok": False, "error": "bad request"}, 400)
                return None
            return data

        def do_GET(self):
            url = urlparse(self.path)
            path = url.path
            if not self._host_ok():
                return self._json({"error": "bad host"}, 403)
            if path.startswith("/icons/") and path.endswith(".png"):
                return self._icon(path[len("/icons/"):-len(".png")], parse_qs(url.query))
            if path in ("/", "/index.html"):
                return self._static("index.html")
            if path.startswith("/static/"):
                return self._static(path[len("/static/"):])
            if path == "/api/advice":
                return self._json(app.advice())
            if path == "/api/catalog":
                return self._json(app.catalog_payload())
            if path == "/api/raw":
                return self._json({k: v for k, v in (app.gsi_raw or {}).items() if k != "auth"})
            if path == "/api/events":
                return self._sse()
            return self._json({"error": "not found"}, 404)

        def _icon(self, name: str, query: dict):
            try:
                height = int((query.get("h") or ["0"])[0])
            except ValueError:
                height = 0
            data = app.icons.png(name, height) if app.icons else None
            if not data:
                return self._json({"error": "no icon"}, 404)
            self._send(200, data, CONTENT_TYPES[".png"], cache="max-age=86400")

        def _static(self, name: str):
            name = name.replace("\\", "/")
            if not name or ".." in name.split("/") or name.startswith("/"):
                return self._json({"error": "bad path"}, 400)
            full = os.path.normpath(os.path.join(paths.WEB_DIR, name))
            if not full.startswith(os.path.normpath(paths.WEB_DIR) + os.sep) or not os.path.isfile(full):
                return self._json({"error": "not found"}, 404)
            with open(full, "rb") as f:
                body = f.read()
            self._send(200, body, CONTENT_TYPES.get(os.path.splitext(full)[1].lower(), "application/octet-stream"))

        def _sse(self):
            q: queue.Queue = queue.Queue(maxsize=4)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            app.subscribers.append(q)
            try:
                first = json.dumps(app.advice(), ensure_ascii=False)
                self.wfile.write(f"event: advice\ndata: {first}\n\n".encode("utf-8"))
                self.wfile.flush()
                while True:
                    try:
                        data = q.get(timeout=15)
                        self.wfile.write(f"event: advice\ndata: {data}\n\n".encode("utf-8"))
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                if q in app.subscribers:
                    app.subscribers.remove(q)
                self.close_connection = True

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows 上 SO_REUSEADDR 允许两个进程同时绑定同一端口，重复启动时请求会被旧进程抢走；
    # 改用独占绑定，让第二个实例直接报「端口被占用」。
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self):
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        # 浏览器关掉页面、请求半路断开都会抛连接错误，不算 bug，不写进运行日志
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def serve(app: App, host: str, port: int) -> tuple[ThreadingHTTPServer, threading.Event]:
    httpd = _Server((host, port), make_handler(app))
    stop = threading.Event()
    threading.Thread(target=app.ticker, args=(stop,), daemon=True).start()
    return httpd, stop
