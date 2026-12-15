"""迷乱奇境成就定义：从本机游戏文件读取成就列表（游戏里的顺序）、中文名，以及「打造古董」成就计入的古董清单。

来源：
  - scripts/dark_carnival_game_mode_achievements.vdata_c（二进制 KV3）：成就顺序、计入的古董清单
  - resource/localization/dark_carnival_game_mode_*.txt：成就的中英文描述
定义文件读不出来时退回到只用本地化文本（没有古董清单）。
"""
from __future__ import annotations

import re
import struct

from . import kv3

VDATA = "scripts/dark_carnival_game_mode_achievements.vdata_c"
LOC_PREFIX = "dota_darkcarnivalachievement_"
REF_PREFIX = "#DOTA_DarkCarnivalAchievement_"
ANTIQUE_ONE = "discover_an_antique"    # 打造一件古董
ANTIQUE_ALL = "discover_all_antiques"  # 打造22件不同的古董
SOUVENIR_ALL = "win_with_all_souvenirs"  # 收集所有纪念品（需击败第一个首领才会计入）
HERO_ALL = "beat_ascension_3_all_heroes"  # 使用所有英雄在木偶王或更高难度下击败科里奥克奇
ALL = "all_achievements"               # 完成所有成就
# 定义文件里这两个成就的规则（2025 年第二幕版本实测）：
#   win_with_all_souvenirs：m_eType = EDarkCarnivalAchievementRequirement_SouvenirCollection、
#     m_bRequireWholeCollection = true，没有逐条列出纪念品 → 清单 = 英雄商店池里能出现的全部纪念品
#     （主池 m_Souvenirs + 补充池 m_FlexSouvenirPool 的并集；npc_items_relics.txt 里 RelicDisabled 的两个不在池里）。
#   beat_ascension_3_all_heroes：EventActionCollection、前缀 dark_carnival_ach_beat_a5_hero_、
#     m_eCondition = BeatWithHero、m_nMinAscension = 4（难度 4 = 木偶王）、m_bRequireWholeCollection = true
#     → 清单 = 商店池里的全部可用英雄（31 位）。
SOUVENIR_COLLECTION = "EDarkCarnivalAchievementRequirement_SouvenirCollection"
PUPPET_KING = 4  # 难度序号：0 小丑、1 王牌小丑、2 宫廷小丑、3 花衣小丑、4 木偶王


def render(text: str) -> tuple[str, str]:
    """去掉游戏界面用的标签（难度徽章、换行、字体等），返回 (正文, 附注)。"""
    parts = re.split(r"<br\s*/?>", text or "", maxsplit=1)

    def clean(s: str) -> str:
        s = re.sub(r"<[^>]*>", "", s).replace("&nbsp;", " ")
        return re.sub(r"\s+", " ", s).strip()

    return clean(parts[0]), clean(parts[1]) if len(parts) > 1 else ""


def number(text: str) -> int | None:
    """取描述里的第一个数字，支持「10 000」「1,000,000」这类写法。"""
    m = re.search(r"\d(?:[\d,\u00a0\u202f ]*\d)?", text or "")
    return int(re.sub(r"\D", "", m.group(0))) if m else None


def requirements(root) -> dict[str, list[dict]]:
    """解析好的成就定义文件 → {成就 id: m_vecRequirements 列表}。不认识的结构返回空字典。"""
    out: dict[str, list[dict]] = {}
    if not isinstance(root, dict):
        return out
    for aid, body in root.items():
        reqs = body.get("m_vecRequirements") if isinstance(body, dict) else None
        if isinstance(reqs, list):
            out[str(aid).lower()] = [r for r in reqs if isinstance(r, dict)]
    return out


def _usable_souvenir(items: dict, name: str) -> bool:
    it = items.get(name) or {}
    return it.get("kind") == "souvenir" and not it.get("disabled")


def souvenir_list(items: dict, pools: dict | None, reqs: list | None = None) -> tuple[list[str], str]:
    """「收集所有纪念品」计入的纪念品清单和来源：
    vdata = 定义文件里逐条列出（m_vecItemNames）；pools = 英雄商店池（主池 + 补充池）的并集；
    items = 读不到商店池时退回到全部没禁用的纪念品（清单不一定准）。"""
    for r in reqs or []:
        names = r.get("m_vecItemNames")
        if isinstance(names, list):
            got = [n for n in dict.fromkeys(names) if isinstance(n, str) and _usable_souvenir(items, n)]
            if got:
                return got, "vdata"
    seen: set[str] = set()
    for h in (pools or {}).values():
        if isinstance(h, dict):
            for key in ("souvenirs", "flex_souvenirs"):
                seen.update(n for n in h.get(key) or [] if isinstance(n, str))
    got = sorted(n for n in seen if _usable_souvenir(items, n))
    if got:
        return got, "pools"
    return sorted(n for n in items if _usable_souvenir(items, n)), "items"


def hero_list(pools: dict | None) -> list[str]:
    """「全英雄木偶王+」计入的英雄：英雄商店池里的全部可用英雄（npc 名，按名字排序）。"""
    return sorted({h["npc"] for h in (pools or {}).values()
                   if isinstance(h, dict) and str(h.get("npc") or "").startswith("npc_dota_hero_")})


def hero_rule(reqs: list | None) -> dict | None:
    """beat_ascension_3_all_heroes 的规则：事件前缀、最低难度（4 = 木偶王）、是否要全部英雄。"""
    r = next((r for r in reqs or [] if r.get("m_sEventActionPrefix") or r.get("m_nMinAscension") is not None), None)
    if not r:
        return None
    lvl = r.get("m_nMinAscension")
    return {"prefix": r.get("m_sEventActionPrefix"), "condition": r.get("m_eCondition"),
            "min_ascension": lvl if isinstance(lvl, int) else None, "whole": bool(r.get("m_bRequireWholeCollection"))}


def base_hero(npc: str | None) -> str | None:
    """GSI 里活动英雄可能带 _dc 后缀（npc_dota_hero_axe_dc），换回商店池里的名字。"""
    if not npc:
        return None
    return npc[:-3] if npc.endswith("_dc") else npc


def build(vpk, loc_cn: dict, loc_en: dict, items: dict, log=print, pools: dict | None = None) -> dict:
    ids: list[str] = []
    antiques: list[str] = []
    source = "vdata"
    raw = None
    try:
        raw = vpk.read(VDATA)
        strs = kv3.resource_strings(raw)
        for s in strs:
            if s.startswith(REF_PREFIX) and not s.lower().endswith("_secret"):
                ids.append(s[len(REF_PREFIX):].lower())
        antiques = list(dict.fromkeys(s for s in strs if (items.get(s) or {}).get("kind") == "antique"))
    except (KeyError, OSError, kv3.KV3Error) as e:
        source = "localization"
        log(f"[提示] 读取成就定义文件失败（{e}），成就列表改用本地化文本，没有「打造古董」的计入清单。")
    if not ids:
        ids = [k[len(LOC_PREFIX):] for k in loc_cn if k.startswith(LOC_PREFIX) and not k.endswith("_secret")]
    reqs: dict[str, list[dict]] = {}
    if raw is not None:
        try:
            reqs = requirements(kv3.resource_parse(raw))
        except (kv3.KV3Error, IndexError, ValueError, TypeError, KeyError, struct.error):
            reqs = {}  # 只读得出字符串表（老格式）：规则细节拿不到，清单按商店池推
    souvenirs, sv_source = souvenir_list(items, pools, reqs.get(SOUVENIR_ALL))

    out = []
    for aid in dict.fromkeys(ids):
        key = LOC_PREFIX + aid
        cn, note = render(loc_cn.get(key) or loc_en.get(key, ""))
        en, _ = render(loc_en.get(key, ""))
        out.append({
            "id": aid,
            "cn": cn or en or aid,
            "en": en,
            "note": note,
            "secret": (key + "_secret") in loc_cn or (key + "_secret") in loc_en,
            "target": number(cn),
        })
    sv_req = next((r for r in reqs.get(SOUVENIR_ALL) or [] if r.get("m_eType")), {})
    return {"source": source, "list": out, "antiques": antiques,
            "souvenirs": souvenirs, "souvenir_source": sv_source,
            "souvenir_rule": {"type": sv_req.get("m_eType"), "whole": bool(sv_req.get("m_bRequireWholeCollection"))}
            if sv_req else None,
            "heroes": hero_list(pools), "hero_rule": hero_rule(reqs.get(HERO_ALL))}
