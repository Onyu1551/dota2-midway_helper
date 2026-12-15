"""「商店选装」图标墙的搜索：按中文名、英文名、内部名（去掉 item_ 前缀）、英文首字母缩写和常用别名过滤。

悬浮面板（floater.py）和详情页（web/app.js）用同一套规则：
  - 大小写不敏感的子串匹配，比较前去掉空格、下划线、撇号、连字符等符号（搜 blackking、black_king 都能命中黑皇杖）；
  - 英文名有两个以上单词时自动生成首字母缩写（Black King Bar → bkb）；
  - ALIASES 里是玩家常用的叫法（大炮 → 代达罗斯之殇），详情页通过 /api/catalog 拿到同一份表；
  - 本英雄商店池（专属古董 / 常规成品）里的命中项排在前面；搜索词非空时，再从全模式能收藏的成品和古董里
    补一组「其他装备（不在本英雄池）」，最多 OTHER_LIMIT 个，免得输入一个常见字就把面板撑得很高。
纯函数，不依赖 tkinter，便于测试。
"""
from __future__ import annotations

import re

OTHER_LIMIT = 14  # 「其他装备」最多显示几个（悬浮面板默认宽度一行 7 个，两行）
OTHER_TITLE = "其他装备（不在本英雄池）"
PLACEHOLDER = "搜索装备（中/英）…"
EMPTY_TEXT = "没有找到匹配的装备"

# 玩家常用叫法：内部名 → 别名。中文名、英文名、内部名和英文缩写已经自动参与匹配，这里只补它们覆盖不到的
ALIASES: dict[str, list[str]] = {
    "item_greater_crit": ["大炮"],
    "item_lesser_crit": ["小炮"],
    "item_ultimate_scepter": ["a杖", "蓝杖"],
    "item_aghanims_shard": ["a晶"],
    "item_bfury": ["bf"],
    "item_satanic": ["大吸"],
    "item_skadi": ["冰眼", "大冰眼"],
    "item_manta": ["分身斧", "分身"],
    "item_mjollnir": ["大电锤", "雷锤"],
    "item_maelstrom": ["电锤", "小电锤"],
    "item_sange_and_yasha": ["双刀", "sny"],
    "item_kaya_and_sange": ["kns"],
    "item_yasha_and_kaya": ["ynk"],
    "item_hurricane_pike": ["大推推"],
    "item_force_staff": ["推推"],
    "item_guardian_greaves": ["大鞋", "卫士鞋"],
    "item_arcane_blink": ["大跳", "智力跳", "跳刀"],
    "item_overwhelming_blink": ["大跳", "力量跳", "跳刀"],
    "item_swift_blink": ["大跳", "敏捷跳", "跳刀"],
    "item_bloodthorn": ["大紫怨"],
    "item_wind_waker": ["大吹风"],
    "item_cyclone": ["吹风"],
    "item_gungir": ["大阿托斯"],
    "item_shivas_guard": ["冰甲"],
    "item_ethereal_blade": ["虚灵刀"],
    "item_radiance": ["大辉耀"],
    "item_desolator": ["暗灭"],
    "item_pipe": ["笛子"],
    "item_power_treads": ["假腿"],
    "item_arcane_boots": ["秘法鞋"],
    "item_solar_crest": ["大勋章"],
}

# 比较前去掉的字符：空白、下划线、撇号、连字符、点、括号、标点
_STRIP = re.compile(r"[\s_'’`\-.·・,，:：;；()（）\[\]【】!！?？/\\]+")


def norm(s) -> str:
    """搜索用的归一化：去掉空格和符号、转小写。"""
    return _STRIP.sub("", str(s or "")).lower()


def acronym(en: str) -> str:
    """英文名的首字母缩写（两个以上单词时）：Black King Bar → bkb；Eul's Scepter of Divinity → esod。"""
    words = re.findall(r"[A-Za-z0-9]+", re.sub(r"['’]s\b", "", str(en or "")))
    return "".join(w[0] for w in words).lower() if len(words) >= 2 else ""


def internal(name: str) -> str:
    """内部名去掉 item_ 前缀：item_greater_crit → greater_crit。"""
    return name[5:] if name.startswith("item_") else name


def keys(name: str, cn: str = "", en: str = "") -> list[str]:
    """一件物品参与匹配的全部关键字（已经归一化，去重）。"""
    out = [norm(cn), norm(en), norm(internal(name)), acronym(en)] + [norm(a) for a in ALIASES.get(name, ())]
    return list(dict.fromkeys(k for k in out if k))


def rank(query: str, ks: list[str]) -> int | None:
    """匹配程度：0 = 某个关键字完全相同，1 = 前缀，2 = 子串；对不上时为 None。query 要先 norm。"""
    if not query:
        return None
    best = None
    for k in ks:
        r = 0 if k == query else 1 if k.startswith(query) else 2 if query in k else None
        if r is not None and (best is None or r < best):
            best = r
            if r == 0:
                break
    return best


def filter_grid(grid: dict, query: str, en_of=None, limit: int = OTHER_LIMIT) -> dict:
    """按搜索词过滤 floater.shop_grid 的结果。
    grid：{"groups": [{"title", "kind", "tiles": [...]}, ...], "others": [...]}，格子至少有 name、cn，
    可以带 en（没有时用 en_of(name) 查）。
    返回 {"groups", "query", "empty", "hits"}：搜索词为空时原样返回本英雄商店池分组（不含其他装备）；
    非空时每组只留命中的（完全相同、前缀、子串依次靠前，同级保持原来的选取率顺序），
    再附上「其他装备」组（最多 limit 个，多出来的件数记在该组的 more 里）。"""
    q = norm(query)
    groups = [g for g in grid.get("groups") or [] if g.get("tiles")]
    if not q:
        return {"groups": groups, "query": "", "empty": False, "hits": sum(len(g["tiles"]) for g in groups)}

    def hit(t):
        return rank(q, keys(t["name"], t.get("cn", ""), t.get("en") or (en_of(t["name"]) if en_of else "")))

    def pick(tiles):
        scored = [(r, i, t) for i, t in enumerate(tiles) for r in [hit(t)] if r is not None]
        return [t for _, _, t in sorted(scored, key=lambda x: (x[0], x[1]))]

    out = []
    seen = set()
    for g in groups:
        tiles = pick(g["tiles"])
        seen.update(t["name"] for t in g["tiles"])
        if tiles:
            out.append(dict(g, tiles=tiles))
    others = pick([t for t in grid.get("others") or [] if t["name"] not in seen])
    if others:
        out.append({"title": OTHER_TITLE, "kind": "other", "tiles": others[:limit],
                    "more": max(0, len(others) - limit)})
    return {"groups": out, "query": q, "empty": not out, "hits": sum(len(g["tiles"]) for g in out)}


def collectible(cat) -> list[str]:
    """全模式能收藏的成品和古董：所有英雄商店池里的装备和古董，加上全部有配方的古董（按名字排序，结果缓存在 cat 上）。"""
    got = getattr(cat, "_collectible", None)
    if got is not None:
        return got
    names: set[str] = set(getattr(cat, "all_antiques", None) or [])
    for h in (getattr(cat, "heroes", None) or {}).values():
        p = h.get("pools") or {}
        names.update(p.get("items") or [])
        names.update(p.get("antiques") or [])
    items = getattr(cat, "items", {}) or {}
    got = sorted(n for n in names if n in items and (items[n].get("cn") or items[n].get("en")))
    try:
        cat._collectible = got
    except AttributeError:
        pass
    return got
