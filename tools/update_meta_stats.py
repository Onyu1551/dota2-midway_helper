"""每天自动更新选取率参考数据 meta_stats.json（GitHub Actions 每天跑一次，也能在本机跑）。只用 Python 标准库。

不需要本机装 Dota 2：物品 / 英雄的数字 ID、物品分类、英雄商店池和技能强化 id 都来自 tools/meta_static_ref.json
（作者在装了 Dota 2 的电脑上用 --export-static 导出；游戏大版本加了新古董、新英雄时重新导出一次）。

用法：
  云端（GitHub Actions）：
    STEAM_API_KEY=... python tools/update_meta_stats.py --out out/meta_stats.json \\
        --mm-cache .mm-cache/mm_details.json --fallback old_meta_stats.json [--matches 5000]
  本机离线复现（用已经下载好的原始样本，不联网）：
    python tools/update_meta_stats.py --from-local dc_5000_matches.json mm_details.json --dry-run \\
        --compare midway/meta_stats.json
  刷新静态参考映射表（需要本机 Dota 2 游戏文件、data/gamedata.json 和 data/tujian.json）：
    python tools/update_meta_stats.py --export-static
  判断两份数据有没有实质变化（只差生成时间算没变化，退出码 0；有变化退出码 1）：
    python tools/update_meta_stats.py --unchanged old.json new.json

数据来源：
  - Steam Web API GetMatchHistoryBySequenceNum：Key 只从环境变量 STEAM_API_KEY 读，日志和报错里都抹掉；
    跳过最新约 1 小时的对局（那时只结算了速死局，会让通关率偏低），取再往前连续的 N 局迷乱奇境
    （game_mode==19 && lobby_type==12 && 1<=玩家数<=4）。
  - Midway of Madness 公开 API（/api/library、/api/publications/<id>）：先看 robots.txt，单线程、每次请求至少隔 1 秒；
    构筑详情缓存在 --mm-cache 里，每天只抓新增的构筑。站点临时不可用时用缓存，缓存也没有就沿用 --fallback 里旧的社区数据。
    迷乱奇境图鉴（miluantujian.com）的 robots.txt 写明 Disallow: /api/，这个脚本不访问它。
高难通关路线：每位英雄从胜利构筑里提炼最多 5 套（heroes[npc].builds，难度 6+ 优先、不够补难度 5，装备高度重合的去重），
  另附 heroes[npc].slug（网站英雄参数，界面拼 https://midwaymadness.org/zh/builds?hero=<slug>&difficulty=6plus）和 n6。
  这些都是新增的可选字段，schema 仍是 1，v1.5.1 的客户端照常校验、忽略它们。
生成的数据写入前严格校验（31 位英雄齐全、Steam 样本至少 500 局、schema 正确、大小合理），不通过时以非 0 退出码结束，不写输出文件。
"""
from __future__ import annotations

import argparse
import copy
import datetime
import http.client
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from midway import metastats  # noqa: E402

STATIC_REF = os.path.join(ROOT, "tools", "meta_static_ref.json")
STATIC_SCHEMA = 1
STEAM_API = "https://api.steampowered.com/IDOTA2Match_570"
MM_BASE = "https://midwaymadness.org"
OPENDOTA_HEROES = "https://api.opendota.com/api/constants/heroes"
UA = "midway-helper-stats/1.0 (+https://github.com/Onyu1551/dota2-midway_helper; daily, <=1 req/s)"
MATCHES = 5000
HIGH = 5  # 难度 5（木偶王）及以上
IGNORE_ITEM_IDS = {0, 12422}  # 空槽、纪念品激活器占位
AFFIX = metastats.AFFIX
TZ = metastats.TZ
SKIP_SEQ = 12000  # 至少跳过最新的这么多个 match_seq_num
MIN_AGE = 3600  # 采样对局必须早于 现在-1 小时开始
PROBE_STEP = 6000
WINDOW = 3000  # 往前扫描的窗口大小（seq_num）
MIN_BYTES, MAX_BYTES = 20 * 1024, 1536 * 1024  # 输出文件大小的合理范围
MIN_COMMUNITY = 100  # 社区难度 5+ 构筑少于这么多条时，认为这次抓取不完整，沿用旧的社区数据
TIME_KEYS = ("generated", "generated_at", "date")  # 只差这几个字段算「没有实质变化」
BUILDS_PER_HERO = 5  # 每位英雄最多提炼这么多套高难通关构筑
BUILD_TOP_DIFF = 6  # 难度 6+ 优先，不够再补难度 5（HIGH）
BUILD_MIN_ITEMS = 4  # 至少这么多件成品 / 古董才算成型的构筑
BUILD_AUGS = 4  # 每套构筑最多列出的强化数
SOUVENIR_PREFIX = "item_dark_carnival_relic_"

EXIT_INVALID = 2  # 校验不通过
EXIT_FETCH = 3  # Steam 数据拉不下来


def log(msg: str) -> None:
    print(msg, flush=True)


def gh(kind: str, msg: str) -> None:
    """GitHub Actions 里显示成 warning / error 注释；本机运行时就是普通的一行。"""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::{kind}::{msg}", flush=True)
    else:
        log(("[警告] " if kind == "warning" else "[错误] ") + msg)


def _date(t: int) -> str:
    return datetime.datetime.fromtimestamp(t, TZ).strftime("%Y-%m-%d")


def write_atomic(path: str, text: str) -> None:
    metastats.write_atomic(path, text.encode("utf-8"))


def read_json(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- 静态参考映射表

def load_static(path: str = STATIC_REF) -> dict:
    ref = read_json(path)
    if ref.get("schema") != STATIC_SCHEMA:
        raise ValueError(f"{path} 的 schema 不是 {STATIC_SCHEMA}")
    for k in ("item_id_to_name", "item_meta", "hero_id_to_npc", "hero_pools", "tujian_augments"):
        if not isinstance(ref.get(k), dict):
            raise ValueError(f"{path} 缺少 {k}")
    return ref


def rules_from_static(ref: dict) -> dict:
    """把静态参考表还原成 metastats.summarize 需要的 gamedata / tujian 子集，以及数字 ID 映射。"""
    items = {n: {"kind": m.get("kind", ""), "cost": m.get("cost", 0), "recipes": [True] if m.get("has_recipes") else [],
                 "exclude_craft": bool(m.get("exclude_craft"))} for n, m in ref["item_meta"].items()}
    pools, heroes, tj_heroes = {}, {}, []
    aug = ref["tujian_augments"]
    for npc, p in ref["hero_pools"].items():
        pools[p["id"]] = {"npc": npc, **{k: list(p.get(k) or []) for k in ("items", "antiques", "souvenirs", "flex_souvenirs")}}
        heroes[npc] = {"cn": p.get("cn"), "en": p.get("en")}
        if npc in aug["heroes"]:
            tj_heroes.append({"id": p["id"], "npc": npc, "cn": p.get("cn"),
                              "augments": [{"id": AFFIX + a} for a in aug["heroes"][npc]]})
    return {
        "gamedata": {"items": items, "pools": pools, "heroes": heroes},
        "tujian": {"heroes": tj_heroes, "generic_augments": [{"id": AFFIX + a} for a in aug.get("generic") or []]},
        "item_ids": {int(k): v for k, v in ref["item_id_to_name"].items()},
        "hero_ids": {int(k): v for k, v in ref["hero_id_to_npc"].items()},
        "short_to_npc": {p["id"]: npc for npc, p in ref["hero_pools"].items()},
        "heroes": sorted(ref["hero_pools"]),
    }


def _http_json(url: str, timeout: float = 20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def opendota_heroes() -> dict[int, str]:
    """OpenDota 公开常量表里的 英雄数字 ID → npc 名，用来核对 / 补全本机游戏文件里读到的。"""
    data = _http_json(OPENDOTA_HEROES)
    return {int(h["id"]): h["name"] for h in data.values() if isinstance(h, dict) and h.get("name")}


def export_static(path: str = STATIC_REF, use_opendota: bool = True) -> dict:
    """从本机游戏文件、data/gamedata.json 和 data/tujian.json 导出静态参考映射表（作者在本机运行）。"""
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import build_meta_stats  # noqa: E402 - 读 VPK 和 dark_carnival 脚本，云端不需要
    from midway import paths

    gd, tj = read_json(paths.GAMEDATA_JSON), read_json(paths.TUJIAN_JSON)
    dota = paths.dota_dir() or (gd.get("game") or {}).get("dota_dir")
    if not dota or not os.path.isdir(dota):
        raise SystemExit("没找到 Dota 2 目录（可设置环境变量 DOTA_DIR）。")
    item_ids, hero_ids = build_meta_stats.id_maps(dota)
    hero_ids = {k: metastats.hero_key(v) for k, v in hero_ids.items()}
    if use_opendota:
        try:
            od = opendota_heroes()
        except (OSError, ValueError, http.client.HTTPException) as e:
            log(f"OpenDota 常量表拉不下来（{e}），只用本机游戏文件里的英雄 ID。")
        else:
            diff = sorted(k for k in od if k in hero_ids and od[k] != hero_ids[k])
            for k in diff:
                log(f"英雄 ID {k}：本机 {hero_ids[k]}，OpenDota {od[k]}（用本机的）")
            added = {k: v for k, v in od.items() if k not in hero_ids}
            hero_ids.update(added)
            log(f"OpenDota 英雄 {len(od)} 个，补上本机没有的 {len(added)} 个")
    tj_by_npc = {h["npc"]: h for h in tj.get("heroes") or []}
    pools_by_npc = {p["npc"]: (hid, p) for hid, p in (gd.get("pools") or {}).items()}
    hero_pools = {}
    for npc in sorted(set(tj_by_npc) | set(pools_by_npc)):
        hid, p = pools_by_npc.get(npc, (None, {}))
        t = tj_by_npc.get(npc) or {}
        names = (gd.get("heroes") or {}).get(npc) or {}
        hero_pools[npc] = {"id": t.get("id") or hid or npc[len(metastats.HERO_PREFIX):],
                           "cn": t.get("cn") or names.get("cn") or npc, "en": t.get("en") or names.get("en") or npc,
                           **{k: list(p.get(k) or []) for k in ("items", "antiques", "souvenirs", "flex_souvenirs")}}
    missing = sorted(set(hero_pools) - set(hero_ids.values()))
    if missing:
        raise SystemExit(f"这些英雄找不到数字 ID：{missing}")
    pool_ants = {a for p in hero_pools.values() for a in p["antiques"]}
    wanted = set(item_ids.values()) | pool_ants | {n for p in hero_pools.values() for n in p["items"]}
    item_meta = {}
    for n in sorted(wanted):
        it = (gd.get("items") or {}).get(n)
        if it and metastats.item_kind(gd, n, pool_ants) in ("antique", "regular"):  # 其余的统计时一律算 other，不用存
            item_meta[n] = {"kind": it.get("kind", ""), "cost": it.get("cost") or 0,
                            "has_recipes": bool(it.get("recipes")), "exclude_craft": bool(it.get("exclude_craft"))}

    def shorts(augs):
        out = []
        for a in augs or []:
            if not a["id"].startswith(AFFIX):
                raise SystemExit(f"强化 id 不是 {AFFIX} 开头：{a['id']}")
            out.append(a["id"][len(AFFIX):])
        return out

    ref = {
        "schema": STATIC_SCHEMA,
        "note": "tools/update_meta_stats.py 的静态参考映射表：由 --export-static 从本机游戏文件和图鉴数据导出，不含个人数据",
        "source": {"client_version": (gd.get("game") or {}).get("client_version"), "tujian_built": tj.get("built"),
                   "gamedata_built": gd.get("built_at")},
        "item_id_to_name": {str(k): item_ids[k] for k in sorted(item_ids)},
        "item_meta": item_meta,
        "hero_id_to_npc": {str(k): hero_ids[k] for k in sorted(hero_ids)},
        "hero_pools": hero_pools,
        "tujian_augments": {"heroes": {npc: shorts(t.get("augments")) for npc, t in sorted(tj_by_npc.items())},
                            "generic": shorts(tj.get("generic_augments"))},
    }
    write_atomic(path, dumps_static(ref))
    log(f"写入 {path}：物品 ID {len(ref['item_id_to_name'])} 个，需分类的物品 {len(item_meta)} 件，"
        f"英雄 ID {len(ref['hero_id_to_npc'])} 个，商店池英雄 {len(hero_pools)} 位"
        f"（{os.path.getsize(path) / 1024:.1f} KB）")
    return ref


def dumps_static(ref: dict) -> str:
    """确定的写法（键排好序），便于看 diff：大表每个条目一行。"""
    def one(v):
        return json.dumps(v, ensure_ascii=False, separators=(",", ":"), sort_keys=True)

    keys = list(ref)
    out = ["{"]
    for i, k in enumerate(keys):
        v, tail = ref[k], ("," if i < len(keys) - 1 else "")
        if isinstance(v, dict) and k in ("item_id_to_name", "item_meta", "hero_id_to_npc", "hero_pools"):
            rows = list(v.items())
            out.append(f"{one(k)}:{{")
            out += [f"{one(a)}:{one(b)}" + ("," if j < len(rows) - 1 else "") for j, (a, b) in enumerate(rows)]
            out.append("}" + tail)
        else:
            out.append(f"{one(k)}:{one(v)}{tail}")
    out.append("}")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- Steam 全服样本

class SteamError(Exception):
    pass


class Steam:
    def __init__(self, key: str, timeout: float = 20, retries: int = 6, pause: float = 0.3, opener=None):
        self.key, self.timeout, self.retries, self.pause = key, timeout, retries, pause
        self.opener = opener or urllib.request.urlopen
        self.calls = 0

    def redact(self, s) -> str:
        return str(s).replace(self.key, "***") if self.key else str(s)

    def get(self, method: str, **params) -> dict:
        qs = urllib.parse.urlencode(dict(params, key=self.key))
        url = f"{STEAM_API}/{method}/v1/?{qs}"
        last = None
        for attempt in range(self.retries):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
                with self.opener(req, timeout=self.timeout) as r:
                    self.calls += 1
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code}"
                if e.code in (401, 403):
                    raise SteamError("Steam 拒绝了请求（HTTP %d），检查 STEAM_API_KEY 是否正确" % e.code) from None
                time.sleep(10 * (attempt + 1) if e.code in (429, 503) else 2 * (attempt + 1))
            except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError,
                    http.client.HTTPException, ValueError) as e:
                last = self.redact(repr(e))
                time.sleep(2 * (attempt + 1))
        raise SteamError(f"请求 {method} 失败：{last}")

    def by_seq(self, start: int) -> list:
        res = self.get("GetMatchHistoryBySequenceNum", start_at_match_seq_num=start, matches_requested=100)
        return (res.get("result") or {}).get("matches") or []


def is_dc(m: dict) -> bool:
    return m.get("game_mode") == 19 and m.get("lobby_type") == 12 and 1 <= len(m.get("players") or []) <= 4


def slim_match(m: dict) -> dict:
    return {"match_id": m.get("match_id"), "match_seq_num": m["match_seq_num"], "radiant_win": bool(m.get("radiant_win")),
            "start_time": m.get("start_time", 0), "duration": m.get("duration", 0),
            "players": [{"hero_id": p.get("hero_id", 0), **{f"item_{i}": p.get(f"item_{i}", 0) for i in range(6)}}
                        for p in m.get("players") or []]}


def fetch_steam(steam: Steam, target: int, now: int | None = None, max_windows: int | None = None) -> tuple[list, dict]:
    """取最新约 1 小时之前、连续 target 局迷乱奇境（按 match_seq_num 从新到旧）。"""
    latest = ((steam.get("GetMatchHistory", matches_requested=1).get("result") or {}).get("matches") or [None])[0]
    if not latest:
        raise SteamError("GetMatchHistory 没有返回对局")
    now = int(now or time.time())
    anchor = latest["match_seq_num"] - SKIP_SEQ
    for _ in range(80):  # 往前探，直到这批对局最晚的也在 1 小时 5 分钟前结束：窗口里的对局（含长局）都已结算
        batch = steam.by_seq(anchor)
        ends = [m.get("start_time", 0) + m.get("duration", 0) for m in batch]
        if ends and now - max(ends) >= MIN_AGE + 300:
            break
        anchor -= PROBE_STEP
        time.sleep(steam.pause)
    else:
        raise SteamError("找不到足够早的对局区间")
    log(f"Steam：最新 seq {latest['match_seq_num']}，从 seq {anchor} 往前取（跳过最新约 1 小时）")
    matches: dict = {}
    stats = {"scanned": 0, "excluded_recent": 0, "rejected_players": 0}
    max_windows = max_windows or (target // 100 + 20)
    w_end, windows = anchor, 0
    while len(matches) < target and windows < max_windows:
        w_start = w_end - WINDOW + 1
        cur = w_start
        while cur <= w_end:
            batch = steam.by_seq(cur)
            if not batch:
                break
            top = cur
            for m in batch:
                seq = m["match_seq_num"]
                top = max(top, seq)
                if seq > w_end:
                    continue
                stats["scanned"] += 1
                if m.get("game_mode") == 19 and m.get("lobby_type") == 12:
                    if not is_dc(m):
                        stats["rejected_players"] += 1
                    elif m.get("start_time", 0) > now - MIN_AGE:
                        stats["excluded_recent"] += 1
                    else:
                        matches[str(m["match_id"])] = slim_match(m)
            if top <= cur:
                break
            cur = top + 1
            time.sleep(steam.pause)
        w_end = w_start - 1
        windows += 1
        log(f"  窗口 {windows}：已扫描 {stats['scanned']} 局，迷乱奇境 {len(matches)} 局，API 调用 {steam.calls} 次")
    final = sorted(matches.values(), key=lambda m: m["match_seq_num"], reverse=True)[:target]
    stats.update(api_calls=steam.calls, seq_range=[final[-1]["match_seq_num"], final[0]["match_seq_num"]] if final else None)
    return final, stats


def steam_runs(matches: list, item_ids: dict, hero_ids: dict) -> tuple[list, dict]:
    """每个玩家一条 {npc, win, items}，和 tools/build_meta_stats.py 的口径一致。"""
    runs, unknown = [], {"items": set(), "heroes": set()}
    for m in matches:
        win = bool(m.get("radiant_win"))
        for p in m["players"]:
            hid = p.get("hero_id", 0)
            if not hid:
                continue
            npc = hero_ids.get(hid)
            if not npc:
                unknown["heroes"].add(hid)
                continue
            names = set()
            for i in range(6):
                iid = p.get(f"item_{i}", 0)
                if iid in IGNORE_ITEM_IDS:
                    continue
                n = item_ids.get(iid)
                if n:
                    names.add(n)
                else:
                    unknown["items"].add(iid)
            runs.append({"npc": npc, "win": win, "items": names})
    if not matches:
        return runs, {"matches": 0, "match_wins": 0, "from": None, "to": None, "unknown": {"items": [], "heroes": []}}
    st = [m["start_time"] for m in matches]
    en = [m["start_time"] + m["duration"] for m in matches]
    return runs, {"matches": len(matches), "match_wins": sum(bool(m.get("radiant_win")) for m in matches),
                  "from": _date(min(st)), "to": _date(max(en)),
                  "unknown": {k: sorted(v) for k, v in unknown.items()}}


# ---------------------------------------------------------------- Midway of Madness 社区构筑

class MMError(Exception):
    pass


class MM:
    """单线程、请求之间至少隔 delay 秒（不低于 1 秒）。"""

    def __init__(self, delay: float = 1.2, timeout: float = 40, retries: int = 4, opener=None, sleep=time.sleep):
        self.delay, self.timeout, self.retries = max(1.0, delay), timeout, retries
        self.opener = opener or urllib.request.urlopen
        self.sleep = sleep
        self._last = 0.0
        self.calls = 0

    def _wait(self):
        gap = time.monotonic() - self._last
        if gap < self.delay:
            self.sleep(self.delay - gap)
        self._last = time.monotonic()

    def raw(self, path: str) -> bytes | None:
        """404 返回 None；其余错误重试后抛 MMError。"""
        last = None
        for attempt in range(self.retries):
            self._wait()
            try:
                req = urllib.request.Request(MM_BASE + path, headers={"User-Agent": UA, "Accept": "application/json"})
                with self.opener(req, timeout=self.timeout) as r:
                    self.calls += 1
                    return r.read()
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return None
                last = f"HTTP {e.code}"
                self.sleep(min(60, 4 * 2 ** attempt))
            except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError,
                    http.client.HTTPException) as e:
                last = repr(e)
                self.sleep(5 * (attempt + 1))
        raise MMError(f"{path}：{last}")

    def json(self, path: str):
        raw = self.raw(path)
        if raw is None:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError as e:
            raise MMError(f"{path}：不是 JSON（{e}）") from None

    def robots_allow(self, paths_: list[str]) -> bool:
        raw = self.raw("/robots.txt")
        rp = urllib.robotparser.RobotFileParser()
        rp.parse((raw or b"").decode("utf-8", "replace").splitlines())  # 没有 robots.txt：全部允许
        return all(rp.can_fetch(UA, MM_BASE + p) for p in paths_)


def slim_detail(d: dict) -> dict:
    """只留统计需要的字段，缩小缓存（和原始抓取脚本的格式一致）。"""
    return {"difficulty": d.get("difficulty"), "won": d.get("won"), "seconds": d.get("seconds"),
            "slot": (d.get("publication") or {}).get("slot"),
            "players": [{"slot": p.get("slot"), "hero": p.get("hero"), "items": p.get("items"), "skills": p.get("skills")}
                        for p in d.get("players") or []]}


def library_path(det_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(det_path)), "mm_library.json")


def _load_cache(path: str):
    try:
        return read_json(path)
    except (OSError, ValueError):
        return None


def fetch_mm(cache_path: str, mm: MM, max_new: int = 2500) -> tuple[dict | None, dict, dict]:
    """增量抓取：返回 (library, details, 状态)。library 为 None 表示网站和缓存都没有可用数据。"""
    lib_path = library_path(cache_path)
    det = _load_cache(cache_path)
    det = det if isinstance(det, dict) else {}
    failed = set(det.pop("_failed", []) or [])
    status = {"library": "fresh", "new": 0, "failed": 0, "cached": len(det), "error": None}
    lib = None
    try:
        if not mm.robots_allow(["/api/library?lang=en", "/api/publications/x?lang=en"]):
            raise MMError("robots.txt 不允许访问这些接口")
        lib = mm.json("/api/library?lang=en")
        if not isinstance(lib, dict) or not isinstance(lib.get("matches"), list):
            raise MMError("/api/library 返回的格式不对")
        write_atomic(lib_path, json.dumps(lib, ensure_ascii=False))
    except MMError as e:
        status["error"] = str(e)
        lib = _load_cache(lib_path)
        status["library"] = "cache" if isinstance(lib, dict) and isinstance(lib.get("matches"), list) else "none"
        if status["library"] == "none":
            return None, det, status
        return lib, det, status  # 网站连不上：不再挨个抓详情
    pubs = [e["publication"]["id"] for e in lib["matches"] if (e.get("publication") or {}).get("id")]
    todo = [p for p in pubs if p not in det][:max(0, max_new)]
    log(f"Midway of Madness：构筑 {len(pubs)} 条，已缓存详情 {len(det)} 条，这次抓 {len(todo)} 条")
    streak = 0
    for i, pid in enumerate(todo, 1):
        try:
            d = mm.json(f"/api/publications/{urllib.parse.quote(pid, safe='')}?lang=en")
            streak = 0
        except MMError as e:
            streak += 1
            d = None
            status["error"] = str(e)
        if d is None:
            failed.add(pid)
        else:
            det[pid] = slim_detail(d)
            failed.discard(pid)
            status["new"] += 1
        if i % 50 == 0 or i == len(todo) or streak >= 5:
            write_atomic(cache_path, json.dumps(dict(det, _failed=sorted(failed)), ensure_ascii=False))
        if streak >= 5:  # 连续失败：网站多半挂了，剩下的明天再抓
            log(f"  连续 {streak} 次失败，停止抓取详情（已抓 {i}/{len(todo)}）")
            break
    if not todo:
        write_atomic(cache_path, json.dumps(dict(det, _failed=sorted(failed)), ensure_ascii=False))
    status["failed"] = len(failed - set(det))
    return lib, det, status


def community_builds(lib: dict, det: dict, short_to_npc: dict) -> tuple[list, dict]:
    """难度 5+ 构筑的纪念品和镶嵌的强化，和 tools/build_meta_stats.py 的口径一致；没有详情的构筑跳过。"""
    builds, total, no_detail = [], 0, 0
    for e in lib.get("matches") or []:
        total += 1
        b = e.get("build") or {}
        if (e.get("difficulty") or 0) < HIGH:
            continue
        pid = (e.get("publication") or {}).get("id")
        if pid not in det:
            no_detail += 1
            continue
        d = det.get(pid) or {}
        slot = d.get("slot", b.get("slot"))
        me = next((p for p in d.get("players") or [] if p.get("slot") == slot), None)
        augs = set()
        for it in (me or {}).get("items") or []:
            for a in it.get("affixes") or []:
                if not a["name"].startswith(AFFIX + "eldritch_"):  # 邪异（负面）词缀不算
                    augs.add(a["name"])
        npc = short_to_npc.get(b.get("hero")) or metastats.HERO_PREFIX + str(b.get("hero"))
        builds.append({"npc": npc, "souvenirs": set(b.get("souvenirs") or []), "augments": augs})
    return builds, {"builds": total, "as_of": lib.get("asOf"), "no_detail": no_detail}


def _build_items(gamedata: dict, pool_ants: set, names) -> list[str]:
    """主装备槽里的成品 / 古董（去掉配件、空槽和纪念品），古董在前，其余按价格从高到低（同价保持原顺序）。"""
    items = (gamedata.get("items") or {})
    out = []
    for n in names:
        if isinstance(n, str) and n not in out and metastats.item_kind(gamedata, n, pool_ants) in ("antique", "regular"):
            out.append(n)
    out.sort(key=lambda n: (metastats.item_kind(gamedata, n, pool_ants) != "antique",
                            -((items.get(n) or {}).get("cost") or 0)))
    return out[:6]


def _player_build(p: dict, gamedata: dict, pool_ants: set, known_augs: set) -> tuple[list, list, list]:
    """一个玩家的 (主装备, 纪念品, 前几个强化)。强化按镶嵌次数从多到少，只留图鉴里有的（邪异词缀、纪念品附带的不算）。"""
    from collections import Counter

    main, souv, augs = [], [], Counter()
    for it in p.get("items") or []:
        n = it.get("name")
        if not isinstance(n, str):
            continue
        if it.get("souvenir") or n.startswith(SOUVENIR_PREFIX):
            if n.startswith(SOUVENIR_PREFIX) and n not in souv:
                souv.append(n)
            continue
        slot = it.get("slot")
        if isinstance(slot, int) and 0 <= slot <= 5:
            main.append((slot, n))
        for a in it.get("affixes") or []:
            s = metastats._short(str((a or {}).get("name") or ""))
            if s in known_augs:
                augs[s] += 1
    items = _build_items(gamedata, pool_ants, [n for _, n in sorted(main, key=lambda x: x[0])])
    return items, souv, [a for a, _ in augs.most_common(BUILD_AUGS)]


def _overlaps(a: list, b: list) -> bool:
    """装备集合高度重合：完全相同、有 5 件相同，或者件数少的那套（至少 4 件）整个包含在另一套里。"""
    sa, sb = set(a), set(b)
    inter = len(sa & sb)
    return sa == sb or inter >= 5 or (inter >= BUILD_MIN_ITEMS and inter == min(len(sa), len(sb)))


def hero_builds(lib: dict, det: dict, rules: dict, per_hero: int = BUILDS_PER_HERO) -> dict:
    """每位英雄最多 per_hero 套高难通关构筑：{npc: {"builds": [...], "n6": 难度 6+ 的主角构筑数}}。
    只用胜利局；难度 6+ 优先（难度高的在前，同难度用时短的在前，满 5~6 件成品的优先），不够再补难度 5；
    同一难度段先用发布者本人（主角槽位）的构筑，不够时补同局其他玩家用这个英雄、至少 4 件成品的构筑；
    装备高度重合的只留排在前面的一条，尽量呈现不同流派。"""
    gd = rules["gamedata"]
    short_to_npc = rules["short_to_npc"]
    pool_ants = {a for p in (gd.get("pools") or {}).values() for a in p.get("antiques") or []}
    hero_augs = {h["npc"]: {metastats._short(a["id"]) for a in h.get("augments") or []}
                 for h in (rules.get("tujian") or {}).get("heroes") or []}
    generic = {metastats._short(a["id"]) for a in (rules.get("tujian") or {}).get("generic_augments") or []}
    cands: dict[str, list] = {}
    n6: dict[str, int] = {}
    seen_runs = set()
    for e in (lib or {}).get("matches") or []:
        pid = (e.get("publication") or {}).get("id")
        d = (det or {}).get(pid) if pid else None
        if not isinstance(d, dict) or d.get("won") is not True:
            continue
        diff = d.get("difficulty") if isinstance(d.get("difficulty"), int) else e.get("difficulty")
        if not isinstance(diff, int) or isinstance(diff, bool) or diff < HIGH:
            continue
        sec = d.get("seconds") if isinstance(d.get("seconds"), int) else e.get("seconds")
        sec = sec if isinstance(sec, int) and not isinstance(sec, bool) and sec > 0 else 0
        slot = d.get("slot", (e.get("build") or {}).get("slot"))
        for p in d.get("players") or []:
            if not isinstance(p, dict):
                continue
            npc = short_to_npc.get(p.get("hero"))
            if not npc:
                continue
            main = p.get("slot") == slot
            if main and diff >= BUILD_TOP_DIFF:
                n6[npc] = n6.get(npc, 0) + 1
            # 同一局可能被不同玩家各自发布：同一局同一个槽位只算一次
            run = (e.get("endedAt"), d.get("seconds"), p.get("slot"), npc)
            if run in seen_runs:
                continue
            seen_runs.add(run)
            items, souv, augs = _player_build(p, gd, pool_ants, hero_augs.get(npc, set()) | generic)
            if len(items) < BUILD_MIN_ITEMS:
                continue
            b = {"id": pid, "diff": diff, "sec": sec, "items": items, "souvenirs": souv, "augments": augs}
            if not main:
                b["ally"] = 1  # 不是发布者本人，是同局队友用这个英雄的构筑
            cands.setdefault(npc, []).append(b)
    out = {}
    for npc in sorted(set(cands) | set(n6)):
        def key(b):
            return (b["diff"] < BUILD_TOP_DIFF, "ally" in b, -b["diff"], len(b["items"]) < 5, b["sec"] or 10 ** 6, b["id"])

        picked: list = []
        for b in sorted(cands.get(npc, []), key=key):
            if len(picked) >= per_hero:
                break
            if not any(_overlaps(b["items"], x["items"]) for x in picked):
                picked.append(b)
        picked.sort(key=lambda b: (-b["diff"], b["sec"] or 10 ** 6))
        out[npc] = {"builds": picked, "n6": n6.get(npc, 0)}
    return out


def attach_builds(data: dict, lib: dict | None, det: dict, rules: dict) -> dict:
    """给每个英雄加上 slug（Midway of Madness 的英雄参数）、n6 和 builds（都是新增的可选字段，v1.5.1 的客户端会忽略）。
    返回统计：{"heroes": 有构筑的英雄数, "heroes6": 有难度 6+ 构筑的英雄数, "builds": 构筑总数}。"""
    npc_to_short = {v: k for k, v in rules["short_to_npc"].items()}
    found = hero_builds(lib, det, rules) if lib else {}
    for npc, h in data["heroes"].items():
        h["slug"] = npc_to_short.get(npc) or npc[len(metastats.HERO_PREFIX):]
        f = found.get(npc) or {}
        h["n6"] = f.get("n6", 0)
        h["builds"] = f.get("builds") or []
    hs = [h["builds"] for h in data["heroes"].values()]
    return {"heroes": sum(1 for b in hs if b), "heroes6": sum(1 for b in hs if any(x["diff"] >= BUILD_TOP_DIFF for x in b)),
            "builds": sum(len(b) for b in hs)}


def merge_community(data: dict, old: dict) -> None:
    """社区数据这次拿不到：把旧文件里的社区部分（每个英雄的 n5 / 纪念品 / 强化 / 高难构筑，全局的通用强化和纪念品）搬过来。"""
    for npc, h in data["heroes"].items():
        o = (old.get("heroes") or {}).get(npc) or {}
        h["n5"] = o.get("n5", 0)
        h["souvenirs"] = o.get("souvenirs") or {}
        h["augments"] = o.get("augments") or {}
        h["n6"] = o.get("n6", 0) if isinstance(o.get("n6"), int) else 0
        h["builds"] = o.get("builds") if isinstance(o.get("builds"), list) else []
    for k in ("generic_augments", "souvenirs"):
        data["global"][k] = (old.get("global") or {}).get(k) or {}
    cm = dict((old.get("meta") or {}).get("community") or {})
    cm["note"] = f"玩家公开的胜利构筑（这次没拿到新数据，沿用 {cm.get('as_of') or '上次'} 的）"
    data["meta"]["community"] = cm


# ---------------------------------------------------------------- 生成与校验

def build(matches: list, lib: dict | None, det: dict, rules: dict, now: datetime.datetime | None = None,
          fallback: dict | None = None) -> tuple[dict, dict]:
    """生成 meta_stats 数据，返回 (数据, 报告)。lib 为 None（或构筑太少）且有 fallback 时沿用旧的社区数据。"""
    now = now or datetime.datetime.now(TZ)
    runs, st = steam_runs(matches, rules["item_ids"], rules["hero_ids"])
    builds, cm = (community_builds(lib, det, rules["short_to_npc"]) if lib else ([], {"builds": 0, "as_of": None,
                                                                                   "no_detail": 0}))
    use_old = fallback is not None and len(builds) < MIN_COMMUNITY
    if use_old:
        builds = []
    wins = sum(r["win"] for r in runs)
    meta = {
        "sampled": st["to"],
        "steam": {"source": "Steam Web API GetMatchHistoryBySequenceNum", "matches": st["matches"],
                  "players": len(runs), "win_players": wins, "match_wins": st["match_wins"],
                  "clear_rate": round(st["match_wins"] / st["matches"] * 100, 1) if st["matches"] else 0.0,
                  "from": st["from"], "to": st["to"], "slots": "item_0~item_5 主装备槽"},
        "community": {"source": "Midway of Madness", "builds": len(builds), "all_builds": cm["builds"],
                      "min_difficulty": HIGH, "heroes": len({b["npc"] for b in builds}), "as_of": cm["as_of"],
                      "note": "玩家公开的胜利构筑"},
        "generated": now.strftime("%Y-%m-%d"),
        "date": now.strftime("%Y-%m-%d"),
        "generated_at": now.isoformat(timespec="seconds"),
    }
    data = metastats.summarize(runs, builds, rules["gamedata"], rules["tujian"], meta)
    if use_old:
        attach_builds(data, None, {}, rules)  # 先补 slug；n6 / builds 下面用旧文件的
        merge_community(data, fallback)
        hs = [h.get("builds") or [] for h in data["heroes"].values()]
        bstat = {"heroes": sum(1 for b in hs if b),
                 "heroes6": sum(1 for b in hs if any(x.get("diff", 0) >= BUILD_TOP_DIFF for x in b)),
                 "builds": sum(len(b) for b in hs)}
    else:
        bstat = attach_builds(data, lib, det, rules)
    report = {"steam": st, "players": len(runs), "community": dict(cm, used=len(builds), fallback=use_old),
              "routes": bstat}
    return data, report


def check(data: dict, rules: dict, min_matches: int = metastats.MIN_MATCHES) -> str:
    """写入前的严格校验，返回要写入的文本；不合格抛 ValueError。"""
    metastats.validate(data, min_heroes=len(rules["heroes"]), min_matches=min_matches)
    missing = [h for h in rules["heroes"] if h not in data["heroes"]]
    if missing:
        raise ValueError(f"缺少英雄：{', '.join(missing)}")
    no_slug = [h for h in rules["heroes"] if not data["heroes"][h].get("slug")]
    if no_slug:
        raise ValueError(f"这些英雄没有 slug：{', '.join(no_slug)}")
    text = metastats.dumps(data)
    if json.loads(text) != json.loads(json.dumps(data)):
        raise ValueError("写出的 JSON 读回来和原数据不一致")
    size = len(text.encode("utf-8"))
    if not MIN_BYTES <= size <= MAX_BYTES:
        raise ValueError(f"文件大小 {size / 1024:.1f} KB 不在合理范围（{MIN_BYTES // 1024}~{MAX_BYTES // 1024} KB）")
    return text


def substantive(data: dict) -> dict:
    """去掉生成时间以后的内容：用来判断有没有实质变化。"""
    d = copy.deepcopy(data)
    for k in TIME_KEYS:
        (d.get("meta") or {}).pop(k, None)
    return d


def diff(a, b, path: str = "", out: list | None = None, limit: int = 20) -> list[str]:
    """两份 JSON 的不同之处（最多 limit 条），dict 不看键的顺序。"""
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.append(f"{path}/{k}: {'只在新数据里' if k not in a else '只在旧数据里'}")
            else:
                diff(a[k], b[k], f"{path}/{k}", out, limit)
            if len(out) >= limit:
                break
    elif a != b:
        out.append(f"{path}: {json.dumps(a, ensure_ascii=False)[:60]} → {json.dumps(b, ensure_ascii=False)[:60]}")
    return out


def describe(data: dict, report: dict) -> str:
    st, cm = data["meta"]["steam"], data["meta"]["community"]
    unk = report["steam"]["unknown"]
    rt = report.get("routes") or {}
    return (f"Steam {st['matches']:,} 局 {st['players']:,} 人次，通关率 {st['clear_rate']}%（{st['from']} ~ {st['to']}）；"
            f"未知物品 ID {len(unk['items'])} 个，未知英雄 ID {len(unk['heroes'])} 个\n"
            f"社区 难度≥{HIGH} 构筑 {cm['builds']:,} 条，英雄 {cm['heroes']} 位（全部 {cm['all_builds']:,} 条，{cm['as_of']}）"
            + ("，沿用旧的社区数据" if report["community"]["fallback"] else "")
            + f"\n高难通关路线：{len(data['heroes'])} 位英雄里 {rt.get('heroes', 0)} 位有构筑（难度 {BUILD_TOP_DIFF}+ 的 "
              f"{rt.get('heroes6', 0)} 位），共 {rt.get('builds', 0)} 套")


# ---------------------------------------------------------------- 命令行

def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="每天自动更新选取率参考数据 meta_stats.json（只用标准库）")
    ap.add_argument("--out", default=os.path.join("out", "meta_stats.json"), help="输出文件（校验通过才写）")
    ap.add_argument("--matches", type=int, default=MATCHES, help=f"Steam 样本局数（默认 {MATCHES}）")
    ap.add_argument("--mm-cache", default=os.path.join(".mm-cache", "mm_details.json"),
                    help="Midway of Madness 构筑详情缓存（同目录还会存 mm_library.json）")
    ap.add_argument("--mm-delay", type=float, default=1.2, help="Midway of Madness 请求间隔秒数（不低于 1.0）")
    ap.add_argument("--mm-max-new", type=int, default=2500, help="每次最多新抓多少条构筑详情")
    ap.add_argument("--fallback", help="旧的 meta_stats.json：社区数据拿不到时沿用它的社区部分")
    ap.add_argument("--static", default=STATIC_REF, help="静态参考映射表")
    ap.add_argument("--from-local", nargs=2, metavar=("DC_JSON", "MM_JSON"),
                    help="离线：用已有的 Steam 对局缓存和构筑详情缓存（mm_library.json 默认在 MM_JSON 同目录）")
    ap.add_argument("--mm-library", help="配合 --from-local：mm_library.json 的路径")
    ap.add_argument("--save-raw", metavar="DIR", help="把这次拉到的 Steam 对局存成 DIR/dc_matches.json，方便离线复现")
    ap.add_argument("--dry-run", action="store_true", help="只生成和校验，不写输出文件")
    ap.add_argument("--compare", metavar="JSON", help="和这份数据比较（忽略生成时间），列出不同之处")
    ap.add_argument("--min-matches", type=int, default=metastats.MIN_MATCHES, help=argparse.SUPPRESS)
    ap.add_argument("--export-static", action="store_true", help="从本机游戏文件导出 tools/meta_static_ref.json")
    ap.add_argument("--no-opendota", action="store_true", help="配合 --export-static：不访问 OpenDota 核对英雄 ID")
    ap.add_argument("--unchanged", nargs=2, metavar=("OLD", "NEW"), help="两份数据只差生成时间时退出码 0，否则 1")
    return ap.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.export_static:
        export_static(args.static, use_opendota=not args.no_opendota)
        return 0
    if args.unchanged:
        try:
            old = read_json(args.unchanged[0])
        except (OSError, ValueError):
            log("旧数据读不出来：算有变化")
            return 1
        same = substantive(old) == substantive(read_json(args.unchanged[1]))
        log("内容没有实质变化" if same else "内容有变化")
        return 0 if same else 1
    if args.matches <= 0:
        gh("error", "--matches 要是正整数")
        return EXIT_INVALID
    rules = rules_from_static(load_static(args.static))
    fallback = None
    if args.fallback:
        try:
            fallback = read_json(args.fallback)
            metastats.validate(fallback, min_heroes=1, min_matches=1)
        except (OSError, ValueError) as e:
            log(f"旧数据 {args.fallback} 不可用（{e}），社区数据拿不到时不沿用。")
            fallback = None

    if args.from_local:
        dc_path, det_path = args.from_local
        cache = read_json(dc_path)
        matches = sorted(cache["matches"].values(), key=lambda m: m["match_seq_num"], reverse=True)[:args.matches]
        lib = read_json(args.mm_library or library_path(det_path))
        det = read_json(det_path)
        det.pop("_failed", None)
        log(f"离线模式：Steam 对局 {len(matches)} 局，构筑 {len(lib.get('matches') or [])} 条，详情 {len(det)} 条")
    else:
        key = os.environ.get("STEAM_API_KEY", "").strip()
        if not key:
            gh("error", "缺少环境变量 STEAM_API_KEY（GitHub 仓库 Settings → Secrets and variables → Actions 里添加）")
            return EXIT_FETCH
        steam = Steam(key)
        try:
            matches, sstat = fetch_steam(steam, args.matches)
        except SteamError as e:
            gh("error", "Steam 数据拉取失败：" + steam.redact(e))
            return EXIT_FETCH
        except Exception as e:  # noqa: BLE001 - 不让 traceback 带出 Key
            gh("error", "Steam 数据拉取出错：" + steam.redact(repr(e)))
            return EXIT_FETCH
        log(f"Steam：{len(matches)} 局，扫描 {sstat['scanned']} 局，API 调用 {sstat['api_calls']} 次，seq {sstat['seq_range']}")
        if args.save_raw:
            write_atomic(os.path.join(args.save_raw, "dc_matches.json"),
                         json.dumps({"matches": {str(m["match_id"]): m for m in matches}}, ensure_ascii=False))
        try:
            lib, det, mstat = fetch_mm(args.mm_cache, MM(args.mm_delay), args.mm_max_new)
        except Exception as e:  # noqa: BLE001 - 社区数据出任何问题都不让整个任务失败
            lib, det, mstat = None, {}, {"library": "none", "error": repr(e)}
        if mstat.get("error"):
            gh("warning", f"Midway of Madness 部分失败（{mstat['error']}），构筑列表用的是 {mstat['library']}")
        log(f"Midway of Madness：新抓 {mstat.get('new', 0)} 条，失败 {mstat.get('failed', 0)} 条，构筑列表来自 {mstat['library']}")

    data, report = build(matches, lib, det, rules, fallback=fallback)
    if report["community"]["fallback"]:
        gh("warning", "这次没拿到足够的社区构筑，沿用旧数据里的社区部分")
    unk = report["steam"]["unknown"]
    if unk["items"] or unk["heroes"]:
        gh("warning", f"静态参考表里没有的 ID：物品 {unk['items'][:20]}，英雄 {unk['heroes']}"
                      "（游戏更新后在本机运行 --export-static 刷新 tools/meta_static_ref.json）")
    log(describe(data, report))
    try:
        text = check(data, rules, args.min_matches)
    except ValueError as e:
        gh("error", f"校验没通过，不写输出文件：{e}")
        return EXIT_INVALID
    log(f"校验通过：{len(data['heroes'])} 位英雄，{len(text.encode('utf-8')) / 1024:.1f} KB，生成于 {data['meta']['generated_at']}")
    if args.compare:
        other = read_json(args.compare)
        d = diff(substantive(other), substantive(data))
        log(f"和 {args.compare} 比较（忽略生成时间）：" + ("内容完全一致" if not d else f"有不同（列出前 {len(d)} 处）"))
        for line in d:
            log("  " + line)
    if args.dry_run:
        log("dry-run：不写输出文件")
        return 0
    write_atomic(args.out, text)
    log(f"写入 {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
