"""大样本选取率参考：装备 / 古董 / 纪念品 / 技能强化在实际对局里有多少人选。

数据是随程序一起发布的静态文件 midway/meta_stats.json（由 tools/build_meta_stats.py 从原始样本生成）：
  - Steam 全服样本：连续 5,000 局迷乱奇境（不分难度），结算时 6 个主装备槽里的装备和古董。
      win_pct = 该英雄通关局里带它的比例，all_pct = 该英雄全部对局里带它的比例，n = 带它的人次。
  - 社区高难样本：Midway of Madness 公开的难度 5（木偶王）及以上胜利构筑，纪念品和镶嵌的强化。
      n5_pct = 该英雄这些构筑里带它的比例，n = 带它的构筑数。
运行时只读这个文件；文件缺失、损坏或版本不对时 load() 返回空的 MetaStats，所有查询都返回 None，不影响助手启动。
"""
from __future__ import annotations

import json
import os

from . import paths

SCHEMA = 1
MIN_HERO_N = 100  # 该英雄全服样本少于这么多人次时，标记为样本少
MIN_HERO_N5 = 10  # 该英雄社区构筑少于这么多条时，标记为样本少
HERO_PREFIX = "npc_dota_hero_"
AFFIX = "item_dark_carnival_affix_"  # 强化 id 的公共前缀，文件里省掉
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
    def __init__(self, data: dict | None = None):
        ok = isinstance(data, dict) and data.get("schema") == SCHEMA and isinstance(data.get("heroes"), dict)
        self.data = data if ok else {}
        self.heroes: dict = self.data.get("heroes") or {}
        g = self.data.get("global") or {}
        self._antiques: dict = g.get("antiques") or {}
        self._regulars: dict = g.get("regulars") or {}
        self._generic: dict = g.get("generic_augments") or {}
        self._souvenirs: dict = g.get("souvenirs") or {}

    def __bool__(self) -> bool:
        return bool(self.heroes)

    # ---- 口径 ----
    def info(self) -> dict | None:
        """样本量与采集日期，给界面写「数据来源」用。"""
        if not self:
            return None
        m = self.data.get("meta") or {}
        st, cm = m.get("steam") or {}, m.get("community") or {}
        return {"sampled": m.get("sampled"),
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

EMPTY = MetaStats()


def load(path: str | None = None, log=None) -> MetaStats:
    """读内置的统计文件；读不到或格式不对时返回空的 MetaStats（只在给了 log 时提示一句）。"""
    path = path or paths.META_STATS_JSON
    try:
        with open(path, encoding="utf-8") as f:
            ms = MetaStats(json.load(f))
    except (OSError, ValueError) as e:
        if log and not isinstance(e, FileNotFoundError):
            log(f"选取率参考数据读不出来（{e}），不显示选取率。")
        return MetaStats()
    if not ms and log:
        log(f"选取率参考数据格式不对（{os.path.basename(path)}），不显示选取率。")
    return ms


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
