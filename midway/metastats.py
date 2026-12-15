"""大样本选取率参考：装备 / 古董 / 纪念品 / 技能强化在实际对局里有多少人选。

数据有两份，格式相同（schema 1）：
  - 随程序发布的 midway/meta_stats.json（tools/build_meta_stats.py 或 tools/update_meta_stats.py 生成）；
  - 每天热更新下载的 data/meta_stats.json：GitHub Actions 每天跑 tools/update_meta_stats.py，发布到仓库的 data 分支，
    助手启动后在后台线程里检查（24 小时一次），有更新的就原子写入并热替换内存里的数据，不用重启。
  load() 取两份里合法且更新（meta.generated_at / date）的一份，所以装了更新的版本不会被旧缓存盖掉，缓存坏了也会退回内置版。
内容：
  - Steam 全服样本：连续 5,000 局迷乱奇境（不分难度），结算时 6 个主装备槽里的装备和古董。
      win_pct = 该英雄通关局里带它的比例，all_pct = 该英雄全部对局里带它的比例，n = 带它的人次。
  - 社区高难样本：Midway of Madness 公开的难度 5（木偶王）及以上胜利构筑，纪念品和镶嵌的强化。
      n5_pct = 该英雄这些构筑里带它的比例，n = 带它的构筑数。
  - 高难通关路线（可选字段，旧数据没有）：heroes[npc].slug（网站英雄参数）、n6（难度 6+ 主角构筑数）、
      builds（最多 5 套：{id, diff, sec, items, souvenirs, augments}，难度 6+ 优先，不够补难度 5）。
两份都缺失、损坏或版本不对时 load() 返回空的 MetaStats，所有查询都返回 None，不影响助手启动。只用标准库。
"""
from __future__ import annotations

import datetime
import http.client
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import __version__, paths

SCHEMA = 1
MIN_HERO_N = 100  # 该英雄全服样本少于这么多人次时，标记为样本少
MIN_HERO_N5 = 10  # 该英雄社区构筑少于这么多条时，标记为样本少
HERO_PREFIX = "npc_dota_hero_"
AFFIX = "item_dark_carnival_affix_"  # 强化 id 的公共前缀，文件里省掉
# 英雄在 Midway of Madness 上难度 6+ 的玩家构筑列表（slug 是 heroes[npc].slug，31 位英雄都核对过能筛出来）
BUILDS_URL = "https://midwaymadness.org/zh/builds?hero={slug}&difficulty=6plus"
BUILD_URL = "https://midwaymadness.org/zh/publications/{id}/"  # 单个构筑的详情页（id 是 builds[].id）
# 文件里每条记录是数组（省体积），字段依次是：
FIELDS = {
    "item": ["win_pct", "all_pct", "n"],  # 该英雄：通关局选取率、全对局选取率、带它的人次
    "pick5": ["n5_pct", "n"],  # 该英雄难度 5+ 胜利构筑：选取率、带它的构筑数
    "global_item": ["win_pct", "all_pct", "n", "sample", "basis"],  # basis=pool：分母是池里有它的人次
    "global_pick5": ["n5_pct", "n", "sample"],
}


def hero_key(npc: str | None) -> str:
    """npc_dota_hero_x_dc / npc_dota_hero_x / x → npc_dota_hero_x。"""
    if not npc:
        return ""
    k = npc[:-3] if npc.endswith("_dc") else npc
    return k if k.startswith(HERO_PREFIX) else HERO_PREFIX + k


def _short(aug_id: str) -> str:
    return aug_id[len(AFFIX):] if aug_id.startswith(AFFIX) else aug_id


def _rec(arr, kind: str, **extra) -> dict | None:
    if not isinstance(arr, list):
        return None
    out = dict(zip(FIELDS[kind], arr))
    out.update(extra)
    return out


class MetaStats:
    def __init__(self, data: dict | None = None, origin: str = "", source: str = ""):
        ok = isinstance(data, dict) and data.get("schema") == SCHEMA and isinstance(data.get("heroes"), dict)
        self.data = data if ok else {}
        self.origin = origin if ok else ""  # bundled（随程序发布）/ cache（热更新下载的）
        self.source = source if ok else ""  # 热更新时的下载来源（jsDelivr / GitHub）
        self.heroes: dict = self.data.get("heroes") or {}
        g = self.data.get("global") or {}
        self._antiques: dict = g.get("antiques") or {}
        self._regulars: dict = g.get("regulars") or {}
        self._generic: dict = g.get("generic_augments") or {}
        self._souvenirs: dict = g.get("souvenirs") or {}

    def __bool__(self) -> bool:
        return bool(self.heroes)

    # ---- 口径 ----
    def date(self) -> str | None:
        """数据日期（北京时间）：meta.date，旧文件没有时用 generated / sampled。"""
        return data_date(self.data) if self else None

    def info(self) -> dict | None:
        """样本量与采集日期，给界面写「数据来源」用。"""
        if not self:
            return None
        m = self.data.get("meta") or {}
        st, cm = m.get("steam") or {}, m.get("community") or {}
        return {"sampled": m.get("sampled"), "date": self.date(), "generated_at": m.get("generated_at"),
                "origin": self.origin or "bundled",
                "steam": {k: st.get(k) for k in ("matches", "players", "clear_rate", "from", "to")},
                "community": {k: cm.get(k) for k in ("source", "builds", "min_difficulty", "heroes", "as_of")}}

    # ---- 查询 ----
    def _hero(self, npc: str | None) -> dict | None:
        h = self.heroes.get(hero_key(npc)) if self else None
        return h if isinstance(h, dict) else None

    def hero(self, npc: str | None) -> dict | None:
        """英雄在全服样本里的出场率（占全部人次的比例）、通关率、人次。"""
        h = self._hero(npc)
        if not h or not h.get("n"):
            return None
        return {"share": h.get("share"), "match_rate": h.get("match_rate"), "clear": h.get("clear"),
                "n": h["n"], "n5": h.get("n5") or 0, "low_sample": h["n"] < MIN_HERO_N}

    def item(self, npc: str | None, name: str) -> dict | None:
        """装备 / 古董：先看该英雄自己的数据（他商店池里的全都有，没人带就是 0）；
        该英雄没有这件的记录时退回全英雄的数据，scope 为 global。"""
        if not self:
            return None
        h = self._hero(npc)
        if h and h.get("n"):
            rec = _rec((h.get("items") or {}).get(name), "item", hero_n=h["n"], scope="hero",
                       low_sample=h["n"] < MIN_HERO_N)
            if rec:
                return rec
        return _rec(self._antiques.get(name) or self._regulars.get(name), "global_item", scope="global")

    def _community(self, npc: str | None, field: str, key: str, fallback: dict | None) -> dict | None:
        if not self:
            return None
        h = self._hero(npc)
        n5 = (h or {}).get("n5") or 0
        if n5:  # 该英雄有社区构筑：没出现过的就是 0
            return _rec((h.get(field) or {}).get(key) or [0.0, 0], "pick5", hero_n=n5, scope="hero",
                        low_sample=n5 < MIN_HERO_N5)
        return _rec((fallback or {}).get(key), "global_pick5", scope="global")

    def souvenir(self, npc: str | None, name: str) -> dict | None:
        """纪念品在该英雄难度 5+ 胜利构筑里的选取率；该英雄没有社区构筑时用全部英雄的。"""
        return self._community(npc, "souvenirs", name, self._souvenirs)

    def augment(self, npc: str | None, aug_id: str) -> dict | None:
        """英雄技能强化（tujian.json 的强化 id）在该英雄难度 5+ 胜利构筑里的选取率。"""
        return self._community(npc, "augments", _short(aug_id), None)

    def generic_augment(self, aug_id: str) -> dict | None:
        """通用强化（强化增幅、物品基础属性……）在全部难度 5+ 胜利构筑里的选取率。"""
        return _rec(self._generic.get(_short(aug_id)), "global_pick5", scope="global") if self else None

    def slug(self, npc: str | None) -> str:
        """Midway of Madness 网站上的英雄参数（gyrocopter、legion_commander……）：数据里没有时用 npc 名去掉前缀。"""
        h = self._hero(npc)
        s = (h or {}).get("slug")
        if isinstance(s, str) and _SLUG.match(s):
            return s
        k = hero_key(npc)
        return k[len(HERO_PREFIX):] if k else ""

    def n6(self, npc: str | None) -> int:
        v = (self._hero(npc) or {}).get("n6")
        return v if _int(v) and v >= 0 else 0

    def builds(self, npc: str | None) -> list[dict]:
        """该英雄的高难通关构筑（难度 6+ 优先）。旧数据没有 builds 字段、或者格式不对的条目：跳过，不报错。"""
        raw = (self._hero(npc) or {}).get("builds")
        if not isinstance(raw, list):
            return []
        return [b for b in raw if _build_ok(b)][:MAX_BUILDS]


def builds_url(slug: str) -> str:
    """该英雄在 Midway of Madness 上难度 6+ 的玩家构筑列表。"""
    return BUILDS_URL.format(slug=urllib.parse.quote(slug or "", safe=""))


def build_url(pub_id: str) -> str:
    return BUILD_URL.format(id=urllib.parse.quote(pub_id or "", safe=""))

EMPTY = MetaStats()

# ---------------------------------------------------------------- 校验与版本

TZ = datetime.timezone(datetime.timedelta(hours=8))  # 日期一律按北京时间
MIN_HEROES = 31  # 热更新数据至少要有这么多英雄（迷乱奇境目前 31 位，新版本只会更多）
MIN_MATCHES = 500  # 热更新数据的 Steam 全服样本至少这么多局
_OLDEST = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
_GROUP_LEN = {"antiques": 5, "regulars": 5, "generic_augments": 3, "souvenirs": 3}


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


_SLUG = re.compile(r"^[a-z0-9_]{1,40}$")
_NAME = re.compile(r"^item_[A-Za-z0-9_]{1,80}$")
_AUG = re.compile(r"^[A-Za-z0-9_]{1,120}$")
MAX_BUILDS = 10


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _build_ok(b) -> bool:
    """一套高难通关构筑：{id, diff, sec, items[≤6], souvenirs[], augments[]}（ally 可选）。"""
    if not (isinstance(b, dict) and isinstance(b.get("id"), str) and 0 < len(b["id"]) <= 64
            and _int(b.get("diff")) and b["diff"] >= 0 and _int(b.get("sec")) and b["sec"] >= 0):
        return False
    items, souv, augs = b.get("items"), b.get("souvenirs", []), b.get("augments", [])
    return (isinstance(items, list) and len(items) <= 6 and all(isinstance(x, str) and _NAME.match(x) for x in items)
            and isinstance(souv, list) and len(souv) <= 8 and all(isinstance(x, str) and _NAME.match(x) for x in souv)
            and isinstance(augs, list) and len(augs) <= 8 and all(isinstance(x, str) and _AUG.match(x) for x in augs))


def _parse_time(s) -> datetime.datetime | None:
    if not isinstance(s, str) or not s.strip():
        return None
    s = s.strip()
    try:
        if len(s) == 10:  # 只有日期：当天北京时间 0 点
            return datetime.datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=TZ)
        t = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=TZ)


def version_key(data: dict | None) -> datetime.datetime:
    """数据有多新：meta.generated_at（精确到秒）> meta.date > meta.generated > meta.sampled；都没有时最旧。"""
    m = (data or {}).get("meta") if isinstance(data, dict) else None
    if isinstance(m, dict):
        for k in ("generated_at", "date", "generated", "sampled"):
            t = _parse_time(m.get(k))
            if t:
                return t
    return _OLDEST


def data_date(data: dict | None) -> str | None:
    m = (data or {}).get("meta") if isinstance(data, dict) else None
    if not isinstance(m, dict):
        return None
    for k in ("date", "generated", "sampled"):
        if _parse_time(m.get(k)):
            return m[k]
    t = _parse_time(m.get("generated_at"))
    return t.astimezone(TZ).strftime("%Y-%m-%d") if t else None


def validate(data, min_heroes: int = MIN_HEROES, min_matches: int = MIN_MATCHES) -> None:
    """严格检查一份 meta_stats 数据（热更新下载的、云端生成的都要过这一关），不合格抛 ValueError 说明原因。"""
    def need(cond, why):
        if not cond:
            raise ValueError(why)

    need(isinstance(data, dict), "不是 JSON 对象")
    need(data.get("schema") == SCHEMA, f"schema 不是 {SCHEMA}")
    need(data.get("fields", FIELDS) == FIELDS, "fields 和本版本的字段顺序不一致")
    meta = data.get("meta")
    need(isinstance(meta, dict), "缺少 meta")
    need(version_key(data) > _OLDEST, "meta 里没有可识别的生成时间")
    st, cm = meta.get("steam"), meta.get("community")
    need(isinstance(st, dict) and isinstance(cm, dict), "meta 缺少 steam / community")
    matches = st.get("matches")
    need(isinstance(matches, int) and not isinstance(matches, bool), "meta.steam.matches 不是整数")
    need(matches >= min_matches, f"Steam 样本只有 {matches} 局（至少 {min_matches} 局）")
    heroes = data.get("heroes")
    need(isinstance(heroes, dict), "缺少 heroes")
    need(len(heroes) >= min_heroes, f"只有 {len(heroes)} 位英雄（至少 {min_heroes} 位）")
    for npc, h in heroes.items():
        need(isinstance(npc, str) and npc.startswith(HERO_PREFIX), f"英雄键不对：{npc!r}")
        need(isinstance(h, dict), f"{npc} 不是对象")
        for k in ("n", "wins", "n5"):
            need(isinstance(h.get(k), int) and not isinstance(h.get(k), bool) and h[k] >= 0, f"{npc}.{k} 不对")
        for k in ("share", "match_rate", "clear"):
            need(_num(h.get(k)), f"{npc}.{k} 不是数字")
        for k, size in (("items", 3), ("souvenirs", 2), ("augments", 2)):
            recs = h.get(k)
            need(isinstance(recs, dict), f"{npc}.{k} 不是对象")
            for name, rec in recs.items():
                need(isinstance(rec, list) and len(rec) == size and all(_num(x) for x in rec),
                     f"{npc}.{k}.{name} 格式不对")
        # 下面几个是 v1.6 新增的可选字段（旧数据没有，v1.5.1 的客户端会忽略）：有就要格式对
        need("slug" not in h or (isinstance(h["slug"], str) and _SLUG.match(h["slug"])), f"{npc}.slug 不对")
        need("n6" not in h or (isinstance(h["n6"], int) and not isinstance(h["n6"], bool) and h["n6"] >= 0),
             f"{npc}.n6 不对")
        if "builds" in h:
            need(isinstance(h["builds"], list) and len(h["builds"]) <= MAX_BUILDS, f"{npc}.builds 不对")
            for i, b in enumerate(h["builds"]):
                need(_build_ok(b), f"{npc}.builds[{i}] 格式不对")
    g = data.get("global")
    need(isinstance(g, dict), "缺少 global")
    for k, size in _GROUP_LEN.items():
        recs = g.get(k)
        need(isinstance(recs, dict), f"global.{k} 不是对象")
        for name, rec in recs.items():
            need(isinstance(rec, list) and len(rec) == size and all(_num(x) for x in rec[:size - (k in ("antiques", "regulars"))]),
                 f"global.{k}.{name} 格式不对")


def _read(path: str) -> tuple[dict | None, str | None]:
    """读一个 JSON 文件，返回 (数据, 出错原因)。文件不存在时两个都是 None。"""
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f), None
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError) as e:
        return None, str(e) or type(e).__name__


def load(path: str | None = None, log=None) -> MetaStats:
    """读选取率参考数据；读不到或格式不对时返回空的 MetaStats（只在给了 log 时提示一句）。
    给了 path 时只读这一个文件；不给时比较 data/meta_stats.json（热更新缓存，严格校验）和随程序发布的内置版，
    取合法且更新的一份（同样新时用缓存：它是手动强制刷新写进去的）。"""
    if path:
        data, err = _read(path)
        if err:
            if log:
                log(f"选取率参考数据读不出来（{err}），不显示选取率。")
            return MetaStats()
        ms = MetaStats(data, origin="bundled")
        if data is not None and not ms and log:
            log(f"选取率参考数据格式不对（{os.path.basename(path)}），不显示选取率。")
        return ms
    cands = []
    cached, err = _read(paths.META_STATS_CACHE)
    if cached is not None:
        try:
            validate(cached)
            cands.append((version_key(cached), 1, MetaStats(cached, origin="cache", source="热更新缓存")))
        except ValueError as e:
            err = str(e)
    if err and log:
        log(f"热更新的选取率数据不可用（{err}），改用内置数据。")
    bundled = load(paths.META_STATS_JSON, log=log)
    if bundled:
        cands.append((version_key(bundled.data), 0, bundled))
    if not cands:
        return MetaStats()
    return max(cands, key=lambda c: (c[0], c[1]))[2]


# ---------------------------------------------------------------- 热更新（后台线程 / 手动）

REMOTE_URLS = (  # 按顺序尝试：jsDelivr 国内一般能直连，GitHub raw 兜底
    ("jsDelivr", "https://cdn.jsdelivr.net/gh/Onyu1551/dota2-midway_helper@data/meta_stats.json"),
    ("GitHub", "https://raw.githubusercontent.com/Onyu1551/dota2-midway_helper/data/meta_stats.json"),
)
FETCH_TIMEOUT = 15  # 每个来源最多等这么多秒
CHECK_INTERVAL = 24 * 3600  # 上次成功检查（或缓存写入）之后，过这么久才再检查
RECHECK_SLEEP = 3600  # 助手一直开着时，后台线程每隔这么久看一次是否又满 24 小时
MAX_BYTES = 4 * 1024 * 1024
USER_AGENT = f"MidwayHelper/{__version__} (+https://github.com/Onyu1551/dota2-midway_helper)"


class UpdateError(Exception):
    pass


def _brief(e: Exception) -> str:
    if isinstance(e, urllib.error.HTTPError):
        return f"HTTP {e.code}"
    if isinstance(e, urllib.error.URLError):
        return f"连不上（{e.reason}）"
    if isinstance(e, (TimeoutError, OSError)) and not str(e):
        return "超时"
    return str(e) or type(e).__name__


def fetch_remote(urls=REMOTE_URLS, timeout: float = FETCH_TIMEOUT, opener=None) -> tuple[dict, str, bytes]:
    """依次从各个来源下载并严格校验，返回第一份合格的 (数据, 来源名, 原始字节)；全部失败抛 UpdateError。"""
    errors = []
    for name, url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json",
                                                       "Cache-Control": "no-cache"})
            with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
                raw = r.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("文件太大")
            data = json.loads(raw.decode("utf-8"))
            validate(data)
            return data, name, raw
        except (OSError, ValueError, http.client.HTTPException) as e:
            errors.append(f"{name} {_brief(e)}")
    raise UpdateError("；".join(errors) or "没有可用的数据源")


def write_atomic(path: str, raw: bytes) -> None:
    """先写同目录的临时文件再 os.replace：写到一半断电或被杀，原文件也不会坏。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def summary_text(ms: MetaStats) -> str:
    m = ms.data.get("meta") or {}
    st, cm = m.get("steam") or {}, m.get("community") or {}
    return f"{st.get('matches') or 0:,} 局全服 / {cm.get('builds') or 0:,} 条难5+"


class Updater:
    """检查远端的 meta_stats.json，比当前用的新就原子写入缓存并调用 apply(新 MetaStats) 热替换。
    current()：返回当前正在用的 MetaStats；apply(ms)：换掉它（server.App.reload_meta）。
    后台检查和手动更新共用一把锁，不会同时下载、同时写文件。"""

    def __init__(self, current, apply, log=print, urls=REMOTE_URLS, cache_path: str | None = None,
                 stamp_path: str | None = None, interval: float = CHECK_INTERVAL, timeout: float = FETCH_TIMEOUT,
                 opener=None, clock=time.time):
        self.current, self.apply, self.log = current, apply, log
        self.urls, self.timeout, self.opener, self.clock = urls, timeout, opener, clock
        self.cache_path = cache_path or paths.META_STATS_CACHE
        self.stamp_path = stamp_path or paths.META_STATS_STAMP
        self.interval = interval
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    # ---- 冷却 ----
    def last_check(self) -> float:
        """上次成功检查的时间：检查记录和缓存文件修改时间里较晚的一个，都没有时是 0。"""
        t = 0.0
        try:
            t = os.path.getmtime(self.cache_path)
        except OSError:
            pass
        data, _ = _read(self.stamp_path)
        if isinstance(data, dict) and _num(data.get("ts")):
            t = max(t, float(data["ts"]))
        return t

    def due(self) -> bool:
        """缓存不存在且从没成功检查过，或者距上次成功检查满 interval：需要检查。"""
        return self.clock() - self.last_check() >= self.interval

    def _stamp(self, source: str, date: str | None) -> None:
        now = self.clock()
        rec = {"ts": now, "checked_at": datetime.datetime.fromtimestamp(now, TZ).isoformat(timespec="seconds"),
               "source": source, "remote_date": date}
        try:
            write_atomic(self.stamp_path, json.dumps(rec, ensure_ascii=False).encode("utf-8"))
        except OSError:
            pass

    # ---- 检查 ----
    def check(self, force: bool = False) -> dict:
        """下载并按需热更新，返回 {ok, updated, date, source, message}。force：手动触发，内容有变（且不比当前旧）也替换。"""
        if not self._lock.acquire(timeout=2 * self.timeout * max(1, len(self.urls)) + 5):
            return self._result(False, False, self.current(), None, "正在更新，请稍后再试")
        try:
            return self._check(force)
        finally:
            self._lock.release()

    def _result(self, ok, updated, ms, source, message) -> dict:
        return {"ok": ok, "updated": updated, "date": ms.date() if ms else None, "source": source, "message": message}

    def _check(self, force: bool) -> dict:
        cur = self.current() or MetaStats()
        try:
            data, source, raw = fetch_remote(self.urls, self.timeout, self.opener)
        except UpdateError as e:
            keep = f"继续使用 {cur.date()} 的数据" if cur else "暂不显示选取率"
            self.log(f"选取率参考这次没更新（{e}），{keep}。")
            return self._result(False, False, cur, None, f"数据源暂时连不上，{keep}")
        self._stamp(source, data_date(data))
        new_key, cur_key = version_key(data), version_key(cur.data)
        if new_key > cur_key or (force and new_key >= cur_key and data != cur.data):
            ms = MetaStats(data, origin="cache", source=source)
            try:
                write_atomic(self.cache_path, raw)
            except OSError as e:  # 写不进 data/（只读目录之类）：这次照样换上，下次启动再下载
                self.log(f"选取率参考数据存不下来（{e}），只在这次运行中使用。")
            self.apply(ms)
            self.log(f"选取率参考已热更新：{ms.date()}（{summary_text(ms)}，来源 {source}）")
            return self._result(True, True, ms, source, f"已热更新至 {ms.date()}")
        self.log(f"选取率参考已是最新：{cur.date()}（来源 {source} 的是 {data_date(data)}）")
        return self._result(True, False, cur, source, "当前已是最新")

    def check_if_due(self) -> dict | None:
        return self.check() if self.due() else None

    # ---- 后台 ----
    def start(self, stop: threading.Event | None = None, first_delay: float = 3.0) -> threading.Thread:
        """启动后台 daemon 线程：先等几秒（不和启动抢网络和磁盘），满 24 小时就检查，之后每小时看一次。"""
        stop = stop or threading.Event()

        def run():
            if stop.wait(first_delay):
                return
            while True:
                try:
                    self.check_if_due()
                except Exception as e:  # noqa: BLE001 - 后台检查出错只记一行，不影响助手
                    self.log(f"选取率参考后台检查出错：{e!r}")
                if stop.wait(RECHECK_SLEEP):
                    return

        self._thread = threading.Thread(target=run, name="meta-stats-update", daemon=True)
        self._thread.start()
        return self._thread


# ---------------------------------------------------------------- 生成（tools/build_meta_stats.py 调用）

def _pct(a: int, b: int) -> float:
    return round(a / b * 100, 1) if b else 0.0


def item_kind(gamedata: dict, name: str, pool_antiques: set) -> str:
    """antique / regular / other：和原始统计脚本的分类一致（常规成品 = 有配方或价格 ≥1400 的商店装备）。"""
    it = (gamedata.get("items") or {}).get(name) or {}
    kind = it.get("kind", "")
    if name in pool_antiques or kind == "antique":
        return "antique"
    if kind in ("souvenir", "augment", "recipe") or name.startswith("item_dark_carnival_"):
        return "other"
    return "regular" if it.get("recipes") or (it.get("cost") or 0) >= 1400 else "other"


def summarize(runs: list[dict], builds: list[dict], gamedata: dict, tujian: dict, meta: dict,
              min_picks: int = 5, min_generic: int = 5) -> dict:
    """把原始样本压成 meta_stats.json 的内容。
    runs：Steam 每个玩家人次 {"npc", "win", "items": set}；builds：难度 5+ 社区构筑 {"npc", "souvenirs": set, "augments": set}。
    每个英雄列出：商店池里的全部装备和古董（没人带也列出，选取率 0），以及池外被带过至少 min_picks 次的装备 / 古董。"""
    from collections import Counter, defaultdict

    pools = {p["npc"]: p for p in (gamedata.get("pools") or {}).values()}
    pool_ants = {a for p in pools.values() for a in p.get("antiques") or []}
    hero_augs = {h["npc"]: {a["id"] for a in h.get("augments") or []} for h in tujian.get("heroes") or []}
    all_hero_augs = set().union(*hero_augs.values()) if hero_augs else set()
    kinds: dict[str, str] = {}

    def kind(n):
        if n not in kinds:
            kinds[n] = item_kind(gamedata, n, pool_ants)
        return kinds[n]

    P, WP = len(runs), sum(1 for r in runs if r["win"])
    h_n, h_w = Counter(), Counter()
    h_pick, h_pick_w = defaultdict(Counter), defaultdict(Counter)
    pick, pick_w, elig, elig_w = Counter(), Counter(), Counter(), Counter()
    for r in runs:
        h = r["npc"]
        h_n[h] += 1
        h_w[h] += r["win"]
        for a in (pools.get(h) or {}).get("antiques") or []:
            elig[a] += 1
            elig_w[a] += r["win"]
        for n in r["items"]:
            if kind(n) in ("antique", "regular"):
                pick[n] += 1
                pick_w[n] += r["win"]
                h_pick[h][n] += 1
                h_pick_w[h][n] += r["win"]

    b_n = Counter(b["npc"] for b in builds)
    b_sv, b_aug = defaultdict(Counter), defaultdict(Counter)
    sv_all, aug_all = Counter(), Counter()
    for b in builds:
        b_sv[b["npc"]].update(b["souvenirs"])
        b_aug[b["npc"]].update(b["augments"])
        sv_all.update(b["souvenirs"])
        aug_all.update(b["augments"])
    B = len(builds)

    matches = (meta.get("steam") or {}).get("matches") or 0  # 对局数：英雄的对局出场率 = 人次 / 对局数
    names = {h["npc"]: h.get("cn") for h in tujian.get("heroes") or []}
    heroes = {}
    for h in sorted(set(h_n) | set(b_n), key=lambda x: (-h_n[x], x)):
        c, w = h_n[h], h_w[h]
        pool = pools.get(h) or {}
        want = list(dict.fromkeys((pool.get("antiques") or []) + (pool.get("items") or [])))
        want += [n for n, k in h_pick[h].most_common() if k >= min_picks and n not in want]
        items = {n: [_pct(h_pick_w[h][n], w), _pct(h_pick[h][n], c), h_pick[h][n]] for n in want} if c else {}
        mine = hero_augs.get(h, set())
        heroes[h] = {
            "cn": names.get(h) or (gamedata.get("heroes") or {}).get(h, {}).get("cn") or h,
            "n": c, "wins": w, "share": _pct(c, P), "match_rate": _pct(c, matches),
            "clear": _pct(w, c), "n5": b_n[h],
            "items": items,
            "souvenirs": {n: [_pct(k, b_n[h]), k] for n, k in b_sv[h].most_common()},
            "augments": {_short(a): [_pct(k, b_n[h]), k] for a, k in b_aug[h].most_common() if a in mine},
        }

    antiques = {}
    for n, k in pick.most_common():
        if kind(n) != "antique":
            continue
        if elig[n]:  # 英雄池里的古董：按池内选取率（分母是池里有它的人次）
            antiques[n] = [_pct(pick_w[n], elig_w[n]), _pct(k, elig[n]), k, elig[n], "pool"]
        else:  # 公共古董（加速护符等）：按全部人次
            antiques[n] = [_pct(pick_w[n], WP), _pct(k, P), k, P, "all"]
    regulars = {n: [_pct(pick_w[n], WP), _pct(k, P), k, P, "all"] for n, k in pick.most_common() if kind(n) == "regular" and k >= min_picks}
    tj_generic = [g["id"] for g in tujian.get("generic_augments") or []]
    generic = {_short(a): [_pct(k, B), k, B] for a, k in aug_all.most_common()
               if a not in all_hero_augs and (k >= min_generic or a in tj_generic)}
    for a in tj_generic:  # 图鉴列出的通用强化都给出数字，没人带就是 0
        generic.setdefault(_short(a), [0.0, 0, B])
    souvenirs = {n: [_pct(k, B), k, B] for n, k in sv_all.most_common()}
    return {"schema": SCHEMA, "meta": meta, "fields": FIELDS, "heroes": heroes,
            "global": {"antiques": antiques, "regulars": regulars, "generic_augments": generic,
                       "souvenirs": souvenirs}}


def dumps(data: dict) -> str:
    """紧凑但便于看 diff 的写法：每个英雄、每个全局分组各占一行。"""
    def one(v):
        return json.dumps(v, ensure_ascii=False, separators=(",", ":"), sort_keys=False)

    out = ["{", f'"schema":{data["schema"]},', f'"meta":{one(data["meta"])},', f'"fields":{one(data["fields"])},',
           '"heroes":{']
    heroes = list(data["heroes"].items())
    out += [f"{one(k)}:{one(v)}" + ("," if i < len(heroes) - 1 else "") for i, (k, v) in enumerate(heroes)]
    out.append("},")
    out.append('"global":{')
    groups = list(data["global"].items())
    out += [f"{one(k)}:{one(v)}" + ("," if i < len(groups) - 1 else "") for i, (k, v) in enumerate(groups)]
    out.append("}}")
    return "\n".join(out) + "\n"
