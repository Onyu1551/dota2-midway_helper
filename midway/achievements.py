"""迷乱奇境成就定义：从本机游戏文件读取成就列表（游戏里的顺序）、中文名，以及「打造古董」成就计入的古董清单。

来源：
  - scripts/dark_carnival_game_mode_achievements.vdata_c（二进制 KV3）：成就顺序、计入的古董清单
  - resource/localization/dark_carnival_game_mode_*.txt：成就的中英文描述
定义文件读不出来时退回到只用本地化文本（没有古董清单）。
"""
from __future__ import annotations

import re

from . import kv3

VDATA = "scripts/dark_carnival_game_mode_achievements.vdata_c"
LOC_PREFIX = "dota_darkcarnivalachievement_"
REF_PREFIX = "#DOTA_DarkCarnivalAchievement_"
ANTIQUE_ONE = "discover_an_antique"    # 打造一件古董
ANTIQUE_ALL = "discover_all_antiques"  # 打造22件不同的古董
ALL = "all_achievements"               # 完成所有成就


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


def build(vpk, loc_cn: dict, loc_en: dict, items: dict, log=print) -> dict:
    ids: list[str] = []
    antiques: list[str] = []
    source = "vdata"
    try:
        strs = kv3.resource_strings(vpk.read(VDATA))
        for s in strs:
            if s.startswith(REF_PREFIX) and not s.lower().endswith("_secret"):
                ids.append(s[len(REF_PREFIX):].lower())
        antiques = list(dict.fromkeys(s for s in strs if (items.get(s) or {}).get("kind") == "antique"))
    except (KeyError, OSError, kv3.KV3Error) as e:
        source = "localization"
        log(f"[提示] 读取成就定义文件失败（{e}），成就列表改用本地化文本，没有「打造古董」的计入清单。")
    if not ids:
        ids = [k[len(LOC_PREFIX):] for k in loc_cn if k.startswith(LOC_PREFIX) and not k.endswith("_secret")]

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
    return {"source": source, "list": out, "antiques": antiques}
