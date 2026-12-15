"""合成 / 购买 / 强化建议的核心逻辑。只依赖数据字典，不依赖 GSI 或 Web，便于单元测试。

术语：
  - 路线(route)：一个配方的一组组件 + 卷轴金额（scroll）。一个物品可以有多条路线。
  - 方案(Plan)：在「已有物品」前提下得到某物品的最省钱做法，是一棵树：
      have = 直接用身上的；buy = 去商店买成品；craft = 用组件合成（可能递归合成中间件）。
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from functools import lru_cache

from . import itemsearch, metastats
from .metastats import MetaStats

BAG_LOCS = ("inventory", "backpack", "stash")
MAX_DEPTH = 4
AUGMENT_PREFIX = "item_dark_carnival_affix_"
RANDOM_AUGMENT = "item_dark_carnival_enchantment_paper"


@dataclass
class Plan:
    item: str
    action: str  # have / buy / craft
    cost: int  # 还需要花的钱（购买 + 卷轴）
    used: Counter = field(default_factory=Counter)  # 消耗掉的已有物品
    children: list = field(default_factory=list)
    scroll: int = 0

    def leaves(self, action: str) -> list["Plan"]:
        out = [self] if self.action == action and not self.children else []
        for c in self.children:
            out.extend(c.leaves(action))
        return out

    def crafts(self) -> list["Plan"]:
        """后序遍历的合成步骤（先合中间件，最后合目标）。"""
        out = []
        for c in self.children:
            out.extend(c.crafts())
        if self.action == "craft":
            out.append(self)
        return out


class Catalog:
    def __init__(self, gamedata: dict, tujian: dict | None = None, meta_stats: MetaStats | None = None):
        self._gamedata = gamedata  # 图鉴热更新（set_tujian）时用同一份游戏数据重建
        self.items: dict = gamedata["items"]
        # 大样本选取率参考（metastats.load()）；没有时各条目的 pick 为 None。
        # 每天热更新后由 set_meta 整个换掉；meta_rev 进分析缓存的键，换数据后旧缓存不会再被用到
        self.meta = meta_stats if meta_stats is not None else MetaStats()
        self.meta_rev = 0
        self.game_heroes: dict = gamedata.get("heroes", {})
        self.shop: dict = gamedata.get("shop") or {}
        self.tujian = tujian
        self.heroes: dict[str, dict] = {}
        self._alias: dict[str, str] = {}
        self.aug_index: dict[str, tuple[str, dict]] = {}
        self.generic_augments: list = []
        self.aug_tiers = ["普通", "罕见", "稀有", "传说"]
        if tujian:
            for h in tujian.get("heroes", []):
                self.heroes[h["id"]] = h
                for k in (h["id"], h.get("npc"), h.get("dc")):
                    if k:
                        self._alias[k] = h["id"]
                for a in h.get("augments", []):
                    self.aug_index[a["id"]] = (h["id"], a)
            self.generic_augments = tujian.get("generic_augments", [])
            self.aug_tiers = tujian.get("aug_tiers") or self.aug_tiers
        # 英雄商店池以游戏文件为准（图鉴可能晚于游戏补丁更新）；技能和强化数值仍来自图鉴
        game_pools: dict = gamedata.get("pools") or {}
        self.pool_source = "game" if game_pools else ("tujian" if self.heroes else "")
        for hid, gp in game_pools.items():
            h = self.heroes.get(hid)
            if h is None:
                names = self.game_heroes.get(gp["npc"]) or {}
                h = {"id": hid, "npc": gp["npc"], "dc": gp["npc"] + "_dc", "cn": names.get("cn") or hid,
                     "en": names.get("en") or hid, "attr": "", "abilities": [], "augments": []}
                for k in (hid, h["npc"], h["dc"]):
                    self._alias[k] = hid
            self.heroes[hid] = dict(h, pools={k: list(gp.get(k) or []) for k in
                                              ("items", "antiques", "souvenirs", "flex_souvenirs")})
        self.all_antiques = sorted(
            n for n, it in self.items.items()
            if it.get("kind") == "antique" and it.get("recipes") and (it.get("cn") or it.get("en"))
        )
        # 图鉴收录的物品 = 本模式能拿到的物品，用来过滤原版里已停用的配方；
        # 没有图鉴时用游戏商店池（含限时特惠）里的物品及其配方树代替
        self.mode_items: set[str] | None = set(tujian["items"]) if tujian and tujian.get("items") else None
        if self.mode_items is None and game_pools:
            roots = [n for gp in game_pools.values() for n in gp.get("items", []) + gp.get("antiques", [])]
            self.mode_items = self._tree(roots + list((self.shop.get("limited") or {}).get("items") or []))
        self._scratch_cache: dict[str, int] = {}
        # 同名的升级物品（死灵书 2/3 级、达贡 2~5 级）加上等级，避免界面上出现多个同名条目
        self._display: dict[str, str] = {}
        leveled_bases: set[str] = set()
        for n, it in self.items.items():
            name = it.get("cn") or it.get("en") or ""
            m = re.fullmatch(r"(item_.+?)_(\d+)", n)
            if name and m and m.group(1) in self.items:
                base = self.items[m.group(1)]
                if (base.get("cn") or base.get("en")) == name:
                    name = f"{name}（{m.group(2)}级）"
                    leveled_bases.add(m.group(1))
            if name:
                self._display[n] = name
        for b in leveled_bases:  # 与图鉴一致：有升级版本的基础物品标为 1 级
            if b in self._display:
                self._display[b] += "（1级）"

    def set_meta(self, meta_stats: MetaStats | None) -> None:
        """热替换选取率参考数据（后台线程调用）：先换引用再让分析缓存失效，正在算的建议用的还是旧数据，算完不会混进新缓存。"""
        self.meta = meta_stats if meta_stats is not None else MetaStats()
        self.meta_rev += 1
        _analyze_static.cache_clear()

    def set_tujian(self, tujian: dict | None) -> None:
        """热替换图鉴数据（后台线程调用）：用同一份游戏数据和选取率另建一个 Catalog，再把各字段换过来。
        原地替换，悬浮窗、商店读屏、选取率更新器手里拿的还是这个对象；meta_rev 也进分析缓存的键，旧缓存不会再被用到。"""
        fresh = Catalog(self._gamedata, tujian, self.meta)
        for k, v in fresh.__dict__.items():
            if k not in ("meta", "meta_rev"):
                setattr(self, k, v)
        self.meta_rev += 1
        _analyze_static.cache_clear()

    def _tree(self, roots: list[str]) -> set[str]:
        """roots 及其配方树里的全部物品。"""
        out: set[str] = set()
        todo = list(roots)
        while todo:
            n = todo.pop().rstrip("*")
            if n in out:
                continue
            out.add(n)
            for r in self.recipes(n):
                todo.extend(r["parts"])
        return out

    def shop_only(self, name: str) -> bool:
        """不能从物品栏合成（全部古董）：配件齐了也要等商店刷出它才能打造。"""
        return bool((self.items.get(name) or {}).get("exclude_craft"))

    # ---- 基本查询 ----
    def cn(self, name: str) -> str:
        if name in self._display:
            return self._display[name]
        if name in self.aug_index:
            _, a = self.aug_index[name]
            labels = "、".join(r["label"] for r in a["rows"] if r.get("label"))
            return f"{a.get('ability_cn') or a.get('ability')}：{labels}" if labels else a.get("ability_cn", name)
        for g in self.generic_augments:
            if g["id"] == name:
                return g["cn"]
        if self.tujian and name in self.tujian.get("items", {}):
            return self.tujian["items"][name].get("cn") or name
        return name

    def kind(self, name: str) -> str:
        it = self.items.get(name)
        if it:
            return it.get("kind", "item")
        if name.startswith(AUGMENT_PREFIX):
            return "augment"
        return "item"

    def recipes(self, name: str) -> list:
        it = self.items.get(name)
        return it.get("recipes", []) if it else []

    def price(self, name: str) -> int:
        it = self.items.get(name)
        cost = it.get("cost", 0) if it else 0
        if cost > 0 or not self.recipes(name):
            return cost
        if name not in self._scratch_cache:
            self._scratch_cache[name] = 0  # 防止循环配方
            p = best_craft(self, name, Counter())
            self._scratch_cache[name] = p.cost if p else 0
        return self._scratch_cache[name]

    def value(self, used: Counter) -> int:
        return sum(self.price(k) * n for k, n in used.items())

    def hero(self, npc_or_id: str | None) -> dict | None:
        if not npc_or_id:
            return None
        key = npc_or_id
        if key in self._alias:
            return self.heroes[self._alias[key]]
        if key.endswith("_dc") and key[:-3] in self._alias:
            return self.heroes[self._alias[key[:-3]]]
        short = key.replace("npc_dota_hero_", "")
        if short in self._alias:
            return self.heroes[self._alias[short]]
        return None

    def hero_display(self, npc: str | None) -> str:
        h = self.hero(npc)
        if h:
            return h.get("cn") or h.get("en") or h["id"]
        if not npc:
            return ""
        base = npc[:-3] if npc.endswith("_dc") else npc
        gh = self.game_heroes.get(base)
        return (gh.get("cn") or gh.get("en")) if gh else base.replace("npc_dota_hero_", "")


# ---------------------------------------------------------------- 方案计算

def _better(cat: Catalog, a: Plan, b: Plan | None) -> bool:
    if b is None:
        return True
    if a.cost != b.cost:
        return a.cost < b.cost
    return cat.value(a.used) > cat.value(b.used)


def _take_wildcard(avail: Counter, part: str) -> str | None:
    base = part[:-1]
    if avail[base] > 0:
        return base
    for k in sorted(avail):
        if avail[k] > 0 and k.startswith(base):
            return k
    return None


def plan_item(cat: Catalog, item: str, avail: Counter, depth: int = 0) -> Plan:
    """拿到 item（作为组件）的最省钱方案：有就直接用，否则在「买成品」和「合成」里取便宜的。"""
    if item.endswith("*"):
        got = _take_wildcard(avail, item)
        if got:
            return Plan(got, "have", 0, Counter({got: 1}))
        item = item[:-1]
    if avail[item] > 0:
        return Plan(item, "have", 0, Counter({item: 1}))
    best = Plan(item, "buy", cat.price(item))
    if depth < MAX_DEPTH:
        craft = best_craft(cat, item, avail, depth)
        if craft and _better(cat, craft, best) and craft.used:
            best = craft
    return best


def best_craft(cat: Catalog, item: str, avail: Counter, depth: int = 0) -> Plan | None:
    """只考虑「合成」得到 item 的最省钱方案；没有配方时返回 None。"""
    best = None
    for route in cat.recipes(item):
        a = Counter(avail)
        total, used, kids = route["scroll"], Counter(), []
        for part in route["parts"]:
            sub = plan_item(cat, part, a, depth + 1)
            for k, n in sub.used.items():
                a[k] -= n
            used.update(sub.used)
            total += sub.cost
            kids.append(sub)
        cand = Plan(item, "craft", total, used, kids, scroll=route["scroll"])
        if _better(cat, cand, best):
            best = cand
    return best


# ---------------------------------------------------------------- 序列化

MIN_NEAR_PROGRESS = 0.1  # 进度低于 10% 的路线不进「差一点」列表（仍会在商店池里显示进度）


def _steps(cat: Catalog, p: Plan) -> list[dict]:
    return [{"name": c.item, "cn": cat.cn(c.item), "scroll": c.scroll,
             "parts": [{"name": k.item, "cn": cat.cn(k.item), "action": k.action} for k in c.children]}
            for c in p.crafts()]


# ---------------------------------------------------------------- 主分析

@lru_cache(maxsize=256)
def _analyze_static(cat_id: int, meta_rev: int, hero_id: str, owned_key: tuple, watch_key: tuple = ()) -> dict:
    cat = _CATALOGS[cat_id]
    owned = Counter(dict(owned_key))
    hero = cat.heroes.get(hero_id) if hero_id else None
    pools = (hero.get("pools") or {}) if hero else {}
    npc = hero["npc"] if hero else None

    def pick(n: str) -> dict | None:  # 大样本选取率参考（该英雄的；没有时是全英雄的）
        return cat.meta.item(npc, n)

    pool_antiques = list(pools.get("antiques") or [])
    pool_items = list(pools.get("items") or [])
    pool = set(pool_antiques) | set(pool_items)
    base_targets = (pool_antiques + pool_items) if hero else list(cat.all_antiques)
    # 同一件古董（和成品装备）一局里一般只做一件：已经拥有的不再作为目标，也不参与「相关」判定，
    # 这样只为它服务的中间件和组件也不会再被推荐。
    base_targets = [t for t in base_targets if owned[t] == 0]
    watched = [t for t in watch_key if owned[t] == 0]
    watch_set = set(watch_key)
    pool_owned = [{"name": t, "cn": cat.cn(t), "price": cat.price(t), "owned": True, "watched": t in watch_set,
                   "pick": pick(t)} for t in pool_antiques if owned[t] > 0]

    # 相关物品：目标（含关注的物品）本身 + 它们配方树里的中间件
    relevant: set[str] = set()

    def walk(name: str, depth: int = 0):
        if name in relevant or depth > MAX_DEPTH:
            return
        relevant.add(name)
        for r in cat.recipes(name):
            for part in r["parts"]:
                if cat.recipes(part.rstrip("*")):
                    walk(part.rstrip("*"), depth + 1)

    for t in watched + base_targets:
        walk(t)

    # 候选：关注 + 基础目标 + 用得上已有物品的任何配方（用于发现「现在就能合」的东西）。
    # 有图鉴数据时，只保留图鉴收录（即本模式能拿到）的物品，过滤掉原版已停用的配方。
    candidates = list(dict.fromkeys(watched + base_targets))
    for name in owned:
        for t in cat.items.get(name, {}).get("into", []):
            if t not in candidates and (t in relevant or cat.mode_items is None or t in cat.mode_items):
                candidates.append(t)

    def parents_in_pool(t: str) -> list[dict]:
        return [{"name": x, "cn": cat.cn(x)} for x in cat.items.get(t, {}).get("into", [])
                if x in pool and owned[x] == 0]

    def make_entry(t: str, plan: Plan) -> dict:
        used_value = cat.value(plan.used)
        buys = plan.leaves("buy")
        crafts = plan.crafts()
        groups: dict[str, dict] = {}
        for b in buys:  # 同一个缺件合并成「×2」
            groups.setdefault(b.item, {"name": b.item, "cn": cat.cn(b.item), "cost": b.cost, "count": 0})["count"] += 1
        in_pool = t in pool
        return {
            "name": t, "cn": cat.cn(t), "kind": cat.kind(t), "in_pool": in_pool, "relevant": t in relevant,
            "watched": t in watch_set, "pick": pick(t),
            "price": cat.price(t), "remaining": plan.cost, "used_value": used_value,
            "progress": round(used_value / (used_value + plan.cost), 3) if used_value + plan.cost else 1.0,
            "scroll_total": sum(c.scroll for c in crafts),
            "used": [{"name": k, "cn": cat.cn(k), "count": n} for k, n in plan.used.items()],
            "missing": [{"name": b.item, "cn": cat.cn(b.item), "cost": b.cost} for b in buys],
            "missing_groups": list(groups.values()),
            "min_missing": min((b.cost for b in buys if b.cost > 0), default=0),
            # 路线里不能从物品栏合成的步骤（古董）：要等商店刷出它们才能打造
            "offer_steps": [{"name": c.item, "cn": cat.cn(c.item)} for c in crafts if cat.shop_only(c.item)],
            "steps": _steps(cat, plan),
            # 本身不在池里、但能继续合成池内物品的中间件（如 臂甲 → 极）
            "leads_to": [] if in_pool else parents_in_pool(t),
        }

    craftable, ready, near, pool_view = [], [], [], []
    for t in candidates:
        if owned[t] > 0:
            continue
        plan = best_craft(cat, t, owned)
        if plan is None:
            continue
        entry = make_entry(t, plan)
        if t in pool_antiques:
            pool_view.append({"name": t, "cn": entry["cn"], "price": entry["price"], "watched": entry["watched"],
                              "pick": entry["pick"],
                              "progress": entry["progress"] if entry["used_value"] else 0.0, "remaining": plan.cost})
        if not plan.used:
            continue
        if not entry["missing"]:
            # 配件齐了：普通装备在商店的「可从物品栏合成」里直接合成；古董要等商店刷出
            (ready if entry["offer_steps"] else craftable).append(entry)
        elif entry["relevant"] and entry["progress"] >= MIN_NEAR_PROGRESS:
            near.append(entry)

    def prio(e):
        return (not e["watched"], not e["in_pool"], e["kind"] != "antique")

    craftable.sort(key=lambda e: (*prio(e), -e["price"]))
    ready.sort(key=lambda e: (*prio(e), -e["price"]))
    near.sort(key=lambda e: (*prio(e), -e["progress"], e["remaining"]))
    near = near[:12]

    # 关注的物品：不管进度多少都单独列出，缺件进购物清单
    watch_entries = []
    for t in watch_key:
        if owned[t] > 0:
            watch_entries.append({"name": t, "cn": cat.cn(t), "kind": cat.kind(t), "owned": True, "pick": pick(t)})
            continue
        plan = best_craft(cat, t, owned) or Plan(t, "buy", cat.price(t))
        e = make_entry(t, plan)
        e["owned"] = False
        e["state"] = ("ready" if e["offer_steps"] else "craftable") if not e["missing"] else "missing"
        watch_entries.append(e)

    def pool_antique(e) -> bool:
        if e["in_pool"]:
            return e["kind"] == "antique"
        return any(cat.kind(x["name"]) == "antique" for x in e["leads_to"])

    sources = [e for e in watch_entries if not e["owned"] and e["missing"]]
    sources += [e for e in near[:8] if not e["watched"]]
    shopping: dict[str, dict] = {}
    for e in sources:
        need = Counter(m["name"] for m in e["missing"])
        for name, n in need.items():
            m = next(x for x in e["missing"] if x["name"] == name)
            s = shopping.setdefault(name, {"name": name, "cn": m["cn"], "cost": m["cost"], "count": 1,
                                           "targets": [], "completes": [], "pool_hits": 0, "pool_antique_hits": 0,
                                           "watch_hits": 0, "completes_watch": 0, "completes_pool_antique": 0})
            s["count"] = max(s["count"], n)
            s["targets"].append({"name": e["name"], "cn": e["cn"], "watched": e["watched"]})
            if len(e["missing"]) == 1:
                s["completes"].append({"name": e["name"], "cn": e["cn"], "scroll": e["scroll_total"],
                                       "shop_only": bool(e["offer_steps"])})
                s["completes_watch"] += int(e["watched"])
                s["completes_pool_antique"] += int(e["in_pool"] and e["kind"] == "antique")
            s["pool_hits"] += int(e["in_pool"])
            s["pool_antique_hits"] += int(pool_antique(e))
            s["watch_hits"] += int(e["watched"])
    # 排序：补完关注的 > 推进关注的 > 补完本英雄池古董的 > 推进本英雄池古董的 > 补完其他东西的 > 推进池内目标多的 > 便宜的。
    # 商店规则里，用得上你已有配件的物品更容易被刷出，所以先集中买同一件古董的配件。
    shop_list = sorted(shopping.values(),
                       key=lambda s: (-s["completes_watch"], -s["watch_hits"], -s["completes_pool_antique"],
                                      -s["pool_antique_hits"], -len(s["completes"]), -s["pool_hits"],
                                      -len(s["targets"]), s["cost"]))

    inventory_into = {}
    for name in owned:
        into = [t for t in cat.items.get(name, {}).get("into", [])
                if owned[t] == 0 and (t in relevant if hero else cat.kind(t) == "antique")]
        inventory_into[name] = [{"name": t, "cn": cat.cn(t)} for t in into]

    # 限时特惠：全英雄共用一个池，部分物品对特定英雄会换成升级版（例如 原力法杖 → 原力靴）
    lim = cat.shop.get("limited") or {}
    disc = lim.get("discount_pct") or 0
    limited = []
    for base in lim.get("items") or []:
        up = ((lim.get("upgrades") or {}).get(base) or {}).get(hero["npc"]) if hero else None
        n = up if up in cat.items else base
        price = cat.price(n)
        limited.append({"name": n, "cn": cat.cn(n), "base": base if n != base else None,
                        "base_cn": cat.cn(base) if n != base else None, "kind": cat.kind(n), "price": price,
                        "sale": int(round(price * (100 - disc) / 100)), "owned": owned[n] > 0,
                        "in_pool": n in pool, "relevant": n in relevant, "watched": n in watch_set, "pick": pick(n)})

    pool_view.sort(key=lambda p: (not p["watched"], -p["progress"], p["remaining"]))
    return {
        "craftable": craftable,
        "ready": ready,
        "near": near,
        "watch": watch_entries,
        "shopping": shop_list[:10],
        "pool_antiques": pool_view,
        "pool_owned": pool_owned,
        "pool_items": [{"name": n, "cn": cat.cn(n), "price": cat.price(n), "owned": owned[n] > 0,
                        "watched": n in watch_set, "pick": pick(n)} for n in pool_items],
        # 不在本英雄商店池里、但全模式能收藏的成品和古董：「商店选装」搜索时补在后面，方便收藏任何装备
        "pool_others": [{"name": n, "cn": cat.cn(n), "en": cat.items[n].get("en") or "", "kind": cat.kind(n),
                         "price": cat.price(n), "owned": owned[n] > 0, "watched": n in watch_set, "pick": pick(n)}
                        for n in itemsearch.collectible(cat) if n not in pool] if hero else [],
        "pool_souvenirs": {k: [{"name": n, "cn": cat.cn(n), "pick": cat.meta.souvenir(npc, n)} for n in pools.get(src) or []]
                           for k, src in (("main", "souvenirs"), ("flex", "flex_souvenirs"))},
        "limited": limited,
        "inventory_into": inventory_into,
        # 高难通关路线（Midway of Madness 难度 6+ 优先的胜利构筑），装备带拥有 / 收藏状态
        "builds": hero_builds(cat, npc, owned, watch_set, pool_antiques) if hero else [],
    }


_CATALOGS: dict[int, Catalog] = {}


def augment_label(cat: Catalog, aug_id: str) -> str:
    """强化的中文标签：英雄强化写「技能名 · 效果」，通用强化写它的中文名；图鉴里没有时退回 id。"""
    full = aug_id if aug_id.startswith(AUGMENT_PREFIX) else AUGMENT_PREFIX + aug_id
    if full in cat.aug_index:
        _, a = cat.aug_index[full]
        labels = "、".join(r["label"] for r in a.get("rows") or [] if r.get("label"))
        ab = a.get("ability_cn") or a.get("ability") or ""
        return f"{ab} · {labels}" if ab and labels else (ab or labels or full)
    for g in cat.generic_augments:
        if g.get("id") == full:
            return g.get("cn") or full
    return full[len(AUGMENT_PREFIX):]


def hero_builds(cat: Catalog, npc: str | None, owned: Counter, watch_set: set, pool_antiques=()) -> list[dict]:
    """该英雄的高难通关构筑（metastats 的 builds），每件装备带上中文名、价格、是不是古董、拥有 / 收藏状态。
    数据里没有 builds（旧缓存）时返回 []。"""
    out = []
    ants = set(pool_antiques)
    for b in cat.meta.builds(npc) if npc else []:
        items = [{"name": n, "cn": cat.cn(n), "price": cat.price(n),
                  "antique": cat.kind(n) == "antique" or n in ants, "owned": owned[n] > 0,
                  "watched": n in watch_set, "known": n in cat.items} for n in b["items"]]
        known = [x for x in items if x["known"]]
        watched = sum(x["watched"] for x in known)
        out.append({
            "id": b["id"], "diff": b["diff"], "sec": b["sec"], "ally": bool(b.get("ally")),
            "url": metastats.build_url(b["id"]),
            "items": items,
            "souvenirs": [{"name": n, "cn": cat.cn(n)} for n in b.get("souvenirs") or []],
            "augments": [{"id": AUGMENT_PREFIX + a if not a.startswith(AUGMENT_PREFIX) else a, "cn": augment_label(cat, a)}
                         for a in b.get("augments") or []],
            "watched_count": watched, "owned_count": sum(x["owned"] for x in items),
            "all_watched": bool(known) and watched == len(known),
        })
    return out


def _ability_level_map(abilities: list[dict]) -> dict[str, int]:
    out = {}
    for a in abilities or []:
        n, lv = a.get("name", ""), int(a.get("level") or 0)
        for k in (n, n[:-3] if n.endswith("_dc") else n + "_dc"):
            out[k] = max(out.get(k, 0), lv)
    return out


def augment_advice(cat: Catalog, hero: dict | None, abilities: list[dict], bag: list[str]) -> dict:
    owned = []
    for name in bag:
        if name.startswith(AUGMENT_PREFIX) or name == RANDOM_AUGMENT:
            owned.append({"name": name, "cn": cat.cn(name) if name != RANDOM_AUGMENT else "随机强化"})
    generic = [dict(g, pick=cat.meta.generic_augment(g["id"])) for g in cat.generic_augments]
    if not hero:
        return {"tiers": cat.aug_tiers, "abilities": [], "generic": generic, "owned": owned, "focus": []}
    levels = _ability_level_map(abilities)
    groups = []
    for i, ab in enumerate(hero.get("abilities", [])):
        augs = [a for a in hero.get("augments", []) if a.get("ability") == ab["id"]]
        if not augs:
            continue
        groups.append({"id": ab["id"], "cn": ab.get("cn") or ab["id"], "ultimate": ab.get("ultimate", False),
                       "innate": ab.get("innate", False), "level": levels.get(ab["id"]), "order": i,
                       "augments": [{"id": a["id"], "rows": a["rows"], "pick": cat.meta.augment(hero["npc"], a["id"])}
                                    for a in augs]})
    known = any(g["level"] is not None for g in groups)
    if known:
        groups.sort(key=lambda g: (-(g["level"] or 0), g["order"]))
    focus = [g["cn"] for g in groups if (g["level"] or 0) > 0][:2] if known else []
    return {"tiers": cat.aug_tiers, "abilities": groups, "generic": generic, "owned": owned, "focus": focus}


def _limited_view(cat: Catalog, rows: list[dict], gold) -> dict:
    """限时特惠池加上和当前金钱有关的判断：只会从价格低于金钱一定倍数的物品里出（都超出时不限）。"""
    lim = cat.shop.get("limited") or {}
    pct = lim.get("max_cost_pct_of_gold")
    cap = gold * pct / 100 if gold is not None and pct else None
    any_under = cap is not None and any(r["sale"] < cap for r in rows)
    items = [dict(r, eligible=None if cap is None else (r["sale"] < cap or not any_under)) for r in rows]
    return {"items": items, "discount_pct": lim.get("discount_pct"), "cap": None if cap is None else int(cap),
            "cap_pct": pct, "late_min_cost": lim.get("late_min_cost"), "slot_weights": lim.get("slot_weights") or {}}


def analyze(cat: Catalog, state: dict, watch: list[str] | tuple = ()) -> dict:
    """state 字段：hero_name, hero_level, gold, items[{name, loc, slot}], abilities[{name, level}]
    watch：关注的物品（最近关注的在前）。"""
    _CATALOGS[id(cat)] = cat
    bag = [it["name"] for it in state.get("items", []) if it.get("loc") in BAG_LOCS and it.get("name")]
    owned = Counter(bag)
    hero = cat.hero(state.get("hero_name"))
    watch_key = tuple(dict.fromkeys(w for w in watch if w in cat.items))
    static = _analyze_static(id(cat), getattr(cat, "meta_rev", 0), hero["id"] if hero else "", tuple(sorted(owned.items())), watch_key)
    gold = state.get("gold")

    def afford(cost):
        return None if gold is None else gold >= cost

    def live(e: dict) -> dict:
        # unlikely：一个缺件都买不起时，商店刷出它的权重会乘上「买不起」系数（游戏规则，约 ×0.04）
        return dict(e, affordable=afford(e["remaining"]),
                    unlikely=bool(gold is not None and e.get("min_missing") and gold < e["min_missing"]))

    craftable = [live(e) for e in static["craftable"]]
    ready = [live(e) for e in static["ready"]]
    near = [live(e) for e in static["near"]]
    watched = [dict(e) if e.get("owned") else live(e) for e in static["watch"]]
    shopping = [dict(s, affordable=afford(s["cost"])) for s in static["shopping"]]

    inventory = []
    for it in state.get("items", []):
        n = it.get("name")
        if not n:
            continue
        inventory.append({"name": n, "cn": cat.cn(n), "slot": it.get("slot"), "loc": it.get("loc"),
                          "kind": cat.kind(n), "into": static["inventory_into"].get(n, [])})

    return {
        "hero": {"npc": state.get("hero_name"), "id": hero["id"] if hero else None,
                 "cn": cat.hero_display(state.get("hero_name")), "level": state.get("hero_level"),
                 "known_pool": bool(hero), "meta": cat.meta.hero(state.get("hero_name")),
                 "builds_url": metastats.builds_url(cat.meta.slug(hero["npc"] if hero else state.get("hero_name"))),
                 "n6": cat.meta.n6(state.get("hero_name"))}
        if state.get("hero_name") else None,
        "meta_stats_info": cat.meta.info(),
        "gold": gold,
        "inventory": inventory,
        "watch": watched,
        "craftable": craftable,
        "ready": ready,
        "near": near,
        "shopping": shopping,
        "pool_antiques": static["pool_antiques"],
        "pool_owned": static["pool_owned"],
        "pool_items": [dict(p, affordable=afford(p["price"])) for p in static["pool_items"]],
        "pool_others": static["pool_others"],
        "pool_souvenirs": static["pool_souvenirs"],
        "limited": _limited_view(cat, static["limited"], gold),
        "shop_weights": cat.shop.get("weights") or {},
        "pool_source": cat.pool_source,
        "augments": augment_advice(cat, hero, state.get("abilities", []), bag),
        "builds": static["builds"],
    }
