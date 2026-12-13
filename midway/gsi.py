"""Dota 2 Game State Integration (GSI)：解析游戏推送的数据、安装配置文件、检查启动项。

GSI 是 Valve 官方提供的数据接口：游戏按配置把英雄、物品、金钱等状态以 HTTP POST 推送到本机，
不读内存、不注入游戏。自 2022-03-11 更新起，需要在 Steam 启动选项里加 -gamestateintegration 才会推送。
"""
from __future__ import annotations

import os
import re
import secrets

from . import kv, paths

CFG_NAME = "gamestate_integration_midway_helper.cfg"
LAUNCH_FLAG = "-gamestateintegration"


def _loc(slot: str) -> str:
    m = re.fullmatch(r"([a-z_]+?)(\d+)", slot)
    kind, idx = (m.group(1), int(m.group(2))) if m else (slot, 0)
    if kind == "slot":
        return "inventory" if idx < 6 else "backpack"
    if kind == "stash":
        return "stash"
    if kind == "teleport":
        return "teleport"
    if "neutral" in kind:
        return "neutral"
    return kind


def parse(payload: dict) -> dict:
    """把 GSI JSON 转成 advisor 需要的精简状态。缺字段时尽量容错。"""
    hero = payload.get("hero") or {}
    player = payload.get("player") or {}
    items_raw = payload.get("items") or {}
    abilities_raw = payload.get("abilities") or {}
    mp = payload.get("map") or {}

    # 观战/多英雄时 hero、player 可能是按队伍嵌套的字典，此处只处理本人视角
    if isinstance(hero, dict) and "name" not in hero and any(isinstance(v, dict) for v in hero.values()):
        hero = {}

    items = []
    for slot, it in items_raw.items():
        if not isinstance(it, dict):
            continue
        name = it.get("name")
        if not name or name == "empty":
            continue
        items.append({"slot": slot, "loc": _loc(slot), "name": name,
                      "charges": it.get("charges"), "item_level": it.get("item_level")})
    order = {"inventory": 0, "backpack": 1, "stash": 2, "neutral": 3, "teleport": 4}
    items.sort(key=lambda x: (order.get(x["loc"], 9), int(re.sub(r"\D", "", x["slot"]) or 0)))

    abilities = []
    for key, ab in abilities_raw.items():
        if isinstance(ab, dict) and ab.get("name"):
            abilities.append({"slot": key, "name": ab["name"], "level": ab.get("level") or 0,
                              "ultimate": bool(ab.get("ultimate"))})
    abilities.sort(key=lambda a: int(re.sub(r"\D", "", a["slot"]) or 0))

    gold = player.get("gold")
    if gold is None and ("gold_reliable" in player or "gold_unreliable" in player):
        gold = (player.get("gold_reliable") or 0) + (player.get("gold_unreliable") or 0)

    return {
        "source": "gsi",
        "hero_name": hero.get("name") or None,
        "hero_level": hero.get("level"),
        "alive": hero.get("alive"),
        "gold": gold,
        "items": items,
        "abilities": abilities,
        "map": {k: mp.get(k) for k in ("name", "customgamename", "game_state", "clock_time", "matchid") if k in mp},
        "player_name": player.get("name"),
    }


def cfg_text(port: int, token: str) -> str:
    return (
        '"midway_helper"\n'
        "{\n"
        f'\t"uri"\t\t"http://127.0.0.1:{port}/gsi"\n'
        '\t"timeout"\t"5.0"\n'
        '\t"buffer"\t\t"0.1"\n'
        '\t"throttle"\t"0.25"\n'
        '\t"heartbeat"\t"10.0"\n'
        '\t"data"\n'
        "\t{\n"
        '\t\t"provider"\t"1"\n'
        '\t\t"map"\t\t"1"\n'
        '\t\t"player"\t"1"\n'
        '\t\t"hero"\t\t"1"\n'
        '\t\t"abilities"\t"1"\n'
        '\t\t"items"\t\t"1"\n'
        "\t}\n"
        '\t"auth"\n'
        "\t{\n"
        f'\t\t"token"\t"{token}"\n'
        "\t}\n"
        "}\n"
    )


def new_token() -> str:
    return secrets.token_urlsafe(18)


def install_cfg(port: int, token: str, dota_dir: str | None = None) -> tuple[str, bool]:
    """写入 GSI 配置。返回 (路径, 是否有变化)。内容不变时不重写。"""
    dota_dir = dota_dir or paths.dota_dir()
    if not dota_dir:
        raise FileNotFoundError("找不到 Dota 2 安装目录")
    gsi_dir = paths.game_paths(dota_dir)["gsi_dir"]
    os.makedirs(gsi_dir, exist_ok=True)
    path = os.path.join(gsi_dir, CFG_NAME)
    text = cfg_text(port, token)
    if os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            if f.read() == text:
                return path, False
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return path, True


def _get_ci(d: dict, *keys):
    cur = d
    for k in keys:
        if not isinstance(cur, dict):
            return None
        nxt = None
        for kk, vv in cur.items():
            if kk.lower() == k.lower():
                nxt = vv
                break
        cur = nxt
    return cur


def launch_options() -> list[dict]:
    """读取各 Steam 账号给 Dota 2 设置的启动选项（只读）。"""
    out = []
    for path in paths.steam_localconfigs():
        try:
            data = kv.load_file(path)
        except OSError:
            continue
        apps = _get_ci(data, "UserLocalConfigStore", "Software", "Valve", "Steam", "apps")
        app = _get_ci(apps, "570") if isinstance(apps, dict) else None
        if not isinstance(app, dict):
            continue
        opts = _get_ci(app, "LaunchOptions") or ""
        account = os.path.basename(os.path.dirname(os.path.dirname(path)))
        out.append({"account": account, "options": opts, "has_flag": LAUNCH_FLAG in opts.split()})
    return out
