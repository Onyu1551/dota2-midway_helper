"""读取「迷乱奇境图鉴」(https://miluantujian.com/) 的公开数据，补充本地游戏文件里拿不到的信息：

  - 每个英雄的商店物品池 / 古董池（游戏里存在二进制 vdata_c 中）
  - 英雄技能强化与技能的对应关系、各稀有度数值（图鉴已整理好中文标签）
  - 物品强化（通用强化）说明

图鉴为玩家非官方整理，数值以游戏内为准。数据只在本地缓存使用。

读取顺序（load）：data/tujian.json（联网下载的）、data/cache 里的原始 data.js、随程序发布的内置兜底
midway/tujian_fallback.json，取合法且日期（built）最新的一份；日期相同时优先本地下载的。启动时不联网，
由 Updater 在后台线程里下载最新图鉴写进 data/tujian.json，失败了隔一会儿静默重试，成功后热替换正在用的 Catalog。
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import urllib.request

from . import paths

SITE = "https://miluantujian.com/"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) midway-helper/0.1 (personal use)"
RAW_CACHE = os.path.join(paths.CACHE_DIR, "miluantujian_data.js")
FETCH_TIMEOUT = 30  # 每个请求最多等这么多秒（data.js 约 685 KB，部分网络很慢）
CHECK_INTERVAL = 24 * 3600  # data/tujian.json 写入后过这么久才再下载
RECHECK_SLEEP = 3600  # 助手一直开着时，后台线程每隔这么久看一次是否又满 24 小时（或上次没下载成功）
RETRY_BACKOFF = (60, 300)  # 后台下载失败后的重试等待（秒）：最多重试这么多次，再失败就等下一轮
# 图鉴来源：local = data/tujian.json（联网下载的），cache = data/cache 里的原始 data.js，bundled = 随程序内置的兜底
ORIGIN_LABELS = {"local": "已同步", "cache": "本地缓存", "bundled": "内置兜底"}
_IGNORED_KEYS = ("fetched_at", "version", "origin")  # 比较两份图鉴内容是否一样时不看这些


class TujianError(RuntimeError):
    pass


def _get(url: str, timeout: float = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def download(timeout: float = FETCH_TIMEOUT) -> tuple[str, str]:
    """返回 (data.js 文本, 版本号)。"""
    try:
        html = _get(SITE, timeout).decode("utf-8", "replace")
        m = re.search(r"data/data\.js\?v=([0-9A-Za-z]+)", html)
        ver = m.group(1) if m else str(int(time.time()))
        text = _get(f"{SITE}data/data.js?v={ver}", timeout).decode("utf-8")
    except Exception as e:  # noqa: BLE001 - 网络错误种类很多，统一包装
        raise TujianError(f"下载图鉴数据失败：{e}") from e
    return text, ver


_REF = re.compile("\u0001(\\d+)\u0002")


def decode(js_text: str) -> dict:
    """把 data.js 里打包的数据还原成与网页 window.MM_DATA 相同的结构（Python 版解包）。"""
    start = js_text.find("})({")
    if start < 0:
        raise TujianError("图鉴数据格式已变化（找不到打包数据）")
    body = js_text[start + 3:].rstrip().rstrip(";").rstrip()
    if body.endswith(")"):
        body = body[:-1]
    try:
        packed = json.loads(body)
        K, X = packed["k"], packed["x"]
    except (ValueError, KeyError) as e:
        raise TujianError(f"图鉴数据格式已变化：{e}") from e

    def s(v: str) -> str:
        return v if "\u0001" not in v else _REF.sub(lambda m: X[int(m.group(1))], v)

    def d(v):
        if isinstance(v, str):
            return s(v)
        if not isinstance(v, list):
            return v
        if v and isinstance(v[0], (int, float)) and not isinstance(v[0], bool):
            if v[0] == -1:
                return [d(x) for x in v[1:]]
            keys = K[int(v[0])]
            return {s(k): d(v[i + 1]) for i, k in enumerate(keys)}
        return [d(x) for x in v]

    D = d(packed["d"])
    for h in D.get("heroes", []):
        ab = {a["id"]: a for a in h.get("abilities", [])}
        for a in h.get("augments", []):
            if "abilityName" not in a and a.get("ability") in ab:
                a["abilityName"] = ab[a["ability"]].get("name", "")
    return D


def _plain(html: str | None) -> str:
    if not html:
        return ""
    t = re.sub(r"<h1>(.*?)</h1>", r"\1：", html)
    t = re.sub(r"<[^>]+>", "", t)
    return re.sub(r"\s+", " ", t).strip()


def trim(D: dict, version: str) -> dict:
    meta = D.get("meta", {})
    heroes = []
    for h in D.get("heroes", []):
        pools = h.get("pools") or {}
        abilities = [
            {"id": a["id"], "cn": a.get("name", ""), "en": a.get("nameEn", ""),
             "ultimate": bool(a.get("ultimate")), "innate": bool(a.get("innate"))}
            for a in h.get("abilities", [])
        ]
        augments = [
            {"id": a["id"], "ability": a.get("ability", ""), "ability_cn": a.get("abilityName", ""),
             "rows": [{"label": r.get("label", ""), "tiers": r.get("tiers", [])} for r in a.get("rows", [])]}
            for a in h.get("augments", [])
        ]
        heroes.append({
            "id": h["id"], "npc": h.get("npc", ""), "dc": h.get("dcVariant") or "",
            "cn": h.get("name", ""), "en": h.get("nameEn", ""), "attr": h.get("attr", ""),
            "pools": {"items": pools.get("items", []), "antiques": pools.get("antiques", [])},
            "abilities": abilities, "augments": augments,
        })
    generic = [
        {"id": a["id"], "cn": a.get("name", ""), "desc": _plain(a.get("desc")),
         "rows": [{"label": r.get("label", ""), "tiers": r.get("tiers", [])} for r in a.get("rows", [])]}
        for a in D.get("genericAugments", [])
    ]
    items = {
        iid: {"cn": it.get("name", ""), "kind": it.get("kind", ""),
              "recipe": (it.get("recipe") or {}).get("components"), "scroll": (it.get("recipe") or {}).get("cost")}
        for iid, it in (D.get("items") or {}).items()
    }
    return {
        "source": SITE,
        "version": version,
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "built": meta.get("built", ""),
        "game_version": meta.get("gameVersion", ""),
        "aug_tiers": meta.get("augTiers") or ["普通", "罕见", "稀有", "传说"],
        "heroes": heroes,
        "generic_augments": generic,
        "items": items,
    }


# ---------------------------------------------------------------- 校验、读取

def validate(data) -> dict:
    """检查一份 trim() 之后的图鉴数据能不能用，不能用时抛 TujianError。"""
    if not isinstance(data, dict):
        raise TujianError("不是 JSON 对象")
    heroes = data.get("heroes")
    if not isinstance(heroes, list) or not heroes:
        raise TujianError("没有英雄数据")
    for h in heroes:
        if not isinstance(h, dict) or not isinstance(h.get("id"), str) or not isinstance(h.get("augments", []), list):
            raise TujianError("英雄数据格式不对")
    if not isinstance(data.get("items"), dict) or not data["items"]:
        raise TujianError("没有物品数据")
    if not isinstance(data.get("generic_augments", []), list):
        raise TujianError("通用强化数据格式不对")
    if not isinstance(data.get("built", ""), str):
        raise TujianError("日期字段格式不对")
    return data


def _key(data: dict) -> tuple[str, str]:
    """新旧比较：图鉴数据日期（built，YYYY-MM-DD 可按字符串比），再看下载时间。"""
    return str(data.get("built") or ""), str(data.get("fetched_at") or "")


def _read_json(path: str) -> tuple[dict | None, str | None]:
    """读一份图鉴 JSON：文件不存在返回 (None, None)；坏了返回 (None, 原因)。"""
    if not os.path.isfile(path):
        return None, None
    try:
        with open(path, encoding="utf-8") as f:
            return validate(json.load(f)), None
    except (OSError, UnicodeDecodeError, ValueError, TujianError) as e:
        return None, str(e) or type(e).__name__


def _read_raw(path: str) -> dict | None:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return validate(trim(decode(f.read()), "cache"))
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError, TujianError):
        return None


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def update_hint(is_frozen: bool | None = None) -> str:
    """缺图鉴时告诉用户怎么补。免安装版（exe）没有 Python，不能让他去跑 python run.py。"""
    if frozen() if is_frozen is None else is_frozen:
        return "点详情页底部的「更新图鉴」按钮，或运行 MidwayHelper.exe --update-tujian"
    return "点详情页底部的「更新图鉴」按钮，或运行 python run.py --update-tujian"


def describe(data: dict | None) -> str:
    """「2026-12-14（内置兜底）」这样的一句，日志和详情页用。"""
    if not data:
        return "无"
    return f"{data.get('built') or '?'}（{ORIGIN_LABELS.get(data.get('origin'), '本地')}）"


def load(auto_fetch: bool = False, log=print, path: str | None = None, raw_path: str | None = None,
         fallback: str | None = None) -> dict | None:
    """读图鉴：本地下载的、本地原始缓存、内置兜底里取合法且最新的一份，返回的字典带 origin 字段。
    默认不联网（启动零等待，下载交给 Updater 在后台做）；auto_fetch=True 且一份都读不到时才同步下载。"""
    path = path or paths.TUJIAN_JSON
    raw_path = raw_path or RAW_CACHE
    fallback = fallback or paths.TUJIAN_FALLBACK_JSON
    cands = []  # (新旧, 优先级, 来源, 数据)：日期相同时优先本地下载的
    local, err = _read_json(path)
    if local:
        cands.append((_key(local), 2, "local", local))
    else:
        if err:
            log(f"本地图鉴 {os.path.basename(path)} 读不了（{err}），改用其他图鉴数据；助手会在后台重新下载。")
        raw = _read_raw(raw_path)
        if raw:
            cands.append((_key(raw), 1, "cache", raw))
    bundled, berr = _read_json(fallback)
    if bundled:
        cands.append((_key(bundled), 0, "bundled", bundled))
    elif berr:
        log(f"内置图鉴读不了（{berr}）。")
    if cands:
        _, _, origin, data = max(cands, key=lambda c: (c[0], c[1]))
        return dict(data, origin=origin)
    if auto_fetch:
        try:
            return update(log)
        except TujianError as e:
            log(f"{e}；将不按英雄过滤古董池，强化建议不可用。可稍后{update_hint()}重试。")
    return None


# ---------------------------------------------------------------- 下载、保存

def _write_atomic(path: str, text: str) -> None:
    """先写同目录的临时文件再 os.replace：写到一半断电或被杀，原文件也不会坏。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def fetch(timeout: float = FETCH_TIMEOUT) -> tuple[dict, str]:
    """下载并解包、校验最新图鉴，返回 (trim 后的数据, 原始 data.js 文本)。不写文件。"""
    text, ver = download(timeout)
    try:
        data = validate(trim(decode(text), ver))
    except (KeyError, TypeError, AttributeError) as e:
        raise TujianError(f"图鉴数据格式已变化：{e!r}") from e
    return data, text


def save(data: dict, text: str | None = None, path: str | None = None, raw_path: str | None = None) -> None:
    """把下载的图鉴写进 data/tujian.json（和原始 data.js 缓存）。"""
    clean = {k: v for k, v in data.items() if k != "origin"}
    if text is not None:
        _write_atomic(raw_path or RAW_CACHE, text)
    _write_atomic(path or paths.TUJIAN_JSON, json.dumps(clean, ensure_ascii=False, indent=1))


def dumps_compact(data: dict) -> str:
    """内置兜底文件（midway/tujian_fallback.json）的格式：去掉来源标记，紧凑 JSON。"""
    return json.dumps({k: v for k, v in data.items() if k != "origin"}, ensure_ascii=False, separators=(",", ":"))


def update(log=print, timeout: float = FETCH_TIMEOUT) -> dict:
    """同步下载最新图鉴并写进 data/tujian.json（--update-tujian 用）。"""
    data, text = fetch(timeout)
    save(data, text)
    log(f"图鉴数据已更新：{len(data['heroes'])} 名英雄（图鉴数据日期 {data['built']}）→ {paths.TUJIAN_JSON}")
    return dict(data, origin="local")


def _content(data: dict | None) -> dict:
    return {k: v for k, v in (data or {}).items() if k not in _IGNORED_KEYS}


# ---------------------------------------------------------------- 后台 / 手动更新

class Updater:
    """下载最新图鉴写进 data/tujian.json，内容有变化就调用 apply(新图鉴) 热替换（server.App.reload_tujian）。
    current()：返回当前正在用的图鉴（Catalog.tujian）。后台检查和手动更新共用一把锁，不会同时下载、同时写文件。"""

    def __init__(self, current, apply, log=print, fetcher=None, saver=None, path: str | None = None,
                 interval: float = CHECK_INTERVAL, backoff=RETRY_BACKOFF, clock=time.time):
        self.current, self.apply, self.log = current, apply, log
        self.fetcher = fetcher or fetch
        self.saver = saver or save
        self.path = path or paths.TUJIAN_JSON
        self.interval, self.backoff, self.clock = interval, tuple(backoff), clock
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def due(self) -> bool:
        """当前没有图鉴、data/tujian.json 不存在、或者写入后满 interval：需要下载。"""
        if not self.current():
            return True
        try:
            return self.clock() - os.path.getmtime(self.path) >= self.interval
        except OSError:
            return True

    def _result(self, ok: bool, updated: bool, data: dict | None, message: str, busy: bool = False) -> dict:
        data = data or {}
        return {"ok": ok, "updated": updated, "busy": busy, "built": data.get("built") or None,
                "origin": data.get("origin") or None, "message": message}

    def check(self) -> dict:
        """下载一次，返回 {ok, updated, busy, built, origin, message}。另一个线程正在下载时立即返回 busy。"""
        if not self._lock.acquire(blocking=False):
            return self._result(False, False, self.current(), "正在更新图鉴，请稍后再试", busy=True)
        try:
            return self._check()
        finally:
            self._lock.release()

    def _check(self) -> dict:
        cur = self.current()
        try:
            data, text = self.fetcher()
        except TujianError as e:
            keep = f"继续使用 {describe(cur)} 的图鉴" if cur else "暂时没有强化建议"
            self.log(f"图鉴这次没更新（{e}），{keep}。")
            return self._result(False, False, cur, f"图鉴更新失败（{e}），{keep}")
        try:
            self.saver(data, text)
        except OSError as e:  # 写不进 data/（只读目录之类）：这次照样换上，下次启动再下载
            self.log(f"图鉴数据存不下来（{e}），只在这次运行中使用。")
        new = dict(data, origin="local")
        built = new.get("built") or "?"
        if cur and _key(new)[0] < _key(cur)[0]:
            self.log(f"线上图鉴（{built}）比正在用的 {describe(cur)} 旧，继续用正在用的。")
            return self._result(True, False, cur, f"线上图鉴（{built}）不比当前的新，继续使用 {describe(cur)}")
        changed = _content(new) != _content(cur)
        if changed or (cur or {}).get("origin") != "local":
            self.apply(new)  # 内容一样但原来用的是内置兜底：也换上，详情页显示「已同步」
        if changed:
            self.log(f"图鉴已热更新：{len(new['heroes'])} 名英雄（图鉴数据日期 {built}，来源 {SITE}）")
            return self._result(True, True, new, f"图鉴已更新（日期 {built}）")
        self.log(f"图鉴已是最新：{built}")
        return self._result(True, False, new, f"图鉴已是最新（日期 {built}）")

    def check_with_retry(self, stop: threading.Event | None = None) -> dict:
        """后台用：失败后按 backoff 等一会儿再试，最多重试 len(backoff) 次；stop 被设置时提前结束。"""
        stop = stop or threading.Event()
        res = self.check()
        for i, wait in enumerate(self.backoff):
            if res["ok"] or res["busy"]:
                break
            self.log(f"图鉴将在 {wait} 秒后重试（第 {i + 1}/{len(self.backoff)} 次）。")
            if stop.wait(wait):
                break
            res = self.check()
        return res

    def start(self, stop: threading.Event | None = None, first_delay: float = 3.0) -> threading.Thread:
        """启动后台 daemon 线程：先等几秒（不和启动抢网络和磁盘），需要时下载，之后每小时看一次。"""
        stop = stop or threading.Event()

        def run():
            if stop.wait(first_delay):
                return
            while True:
                try:
                    if self.due():
                        self.check_with_retry(stop)
                except Exception as e:  # noqa: BLE001 - 后台更新出错只记一行，不影响助手
                    self.log(f"图鉴后台更新出错：{e!r}")
                if stop.wait(RECHECK_SLEEP):
                    return

        self._thread = threading.Thread(target=run, name="tujian-update", daemon=True)
        self._thread.start()
        return self._thread
