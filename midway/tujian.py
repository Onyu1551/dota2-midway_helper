"""读取「迷乱奇境图鉴」(https://miluantujian.com/) 的公开数据，补充本地游戏文件里拿不到的信息：

  - 每个英雄的商店物品池 / 古董池（游戏里存在二进制 vdata_c 中）
  - 英雄技能强化与技能的对应关系、各稀有度数值（图鉴已整理好中文标签）
  - 物品强化（通用强化）说明

图鉴为玩家非官方整理，数值以游戏内为准。数据只在本地缓存使用。
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request

from . import paths

SITE = "https://miluantujian.com/"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) midway-helper/0.1 (personal use)"
RAW_CACHE = os.path.join(paths.CACHE_DIR, "miluantujian_data.js")


class TujianError(RuntimeError):
    pass


def _get(url: str, timeout: float = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def download(timeout: float = 30) -> tuple[str, str]:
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


def update(log=print) -> dict:
    text, ver = download()
    data = trim(decode(text), ver)
    os.makedirs(paths.CACHE_DIR, exist_ok=True)
    with open(RAW_CACHE, "w", encoding="utf-8") as f:
        f.write(text)
    with open(paths.TUJIAN_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    log(f"图鉴数据已更新：{len(data['heroes'])} 名英雄（图鉴数据日期 {data['built']}）→ {paths.TUJIAN_JSON}")
    return data


def load(auto_fetch: bool = True, log=print) -> dict | None:
    if os.path.isfile(paths.TUJIAN_JSON):
        with open(paths.TUJIAN_JSON, encoding="utf-8") as f:
            return json.load(f)
    if os.path.isfile(RAW_CACHE):
        with open(RAW_CACHE, encoding="utf-8") as f:
            data = trim(decode(f.read()), "cache")
        with open(paths.TUJIAN_JSON, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        return data
    if auto_fetch:
        try:
            return update(log)
        except TujianError as e:
            log(f"{e}；将不按英雄过滤古董池，强化建议不可用。可稍后运行 python run.py --update-tujian 重试。")
    return None
