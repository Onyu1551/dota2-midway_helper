"""Dota 2 Game State Integration (GSI)：解析游戏推送的数据、安装配置文件、检查启动项。

GSI 是 Valve 官方提供的数据接口：游戏按配置把英雄、物品、金钱等状态以 HTTP POST 推送到本机，
不读内存、不注入游戏。自 2022-03-11 更新起，需要在 Steam 启动选项里加 -gamestateintegration 才会推送。
"""
from __future__ import annotations

import difflib
import os
import re
import secrets
import unicodedata

from . import kv, paths

CFG_NAME = "gamestate_integration_midway_helper.cfg"
LAUNCH_FLAG = "-gamestateintegration"
_FLAG_BODY = LAUNCH_FLAG.lstrip("-")
# 游戏只按半角空格和制表符分隔启动参数
_ASCII_SEP = re.compile(r"[ \t]+")
_OTHER_SPACE = re.compile("[\u00a0\u1680\u2000-\u200b\u202f\u205f\u3000\ufeff]")  # 全角空格、不换行空格等
_DASHES = dict.fromkeys(map(ord, "\u2010\u2011\u2012\u2013\u2014\u2015\u2212\ufe58\ufe63\uff0d"), "-")
# 写法有问题时的说明，按从具体到笼统排列（几处都有问题时报最具体的那个）
FLAG_PROBLEMS = {
    "space": "和别的选项之间用的是全角空格",
    "width": "用了全角或中文符号",
    "case": "大小写不对",
    "prefix": "开头的减号不对",
    "glued": "和别的字符连在一起了",
    "typo": "拼写不对",
}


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


def _norm(token: str) -> str:
    """全角转半角、各种横线转成减号、转小写。"""
    return unicodedata.normalize("NFKC", token).translate(_DASHES).lower()


def _token_problem(token: str) -> str | None:
    """这一段像不像写错了的 -gamestateintegration；像的话返回问题类型。"""
    if _OTHER_SPACE.search(token):
        if any(part and _norm(part) == LAUNCH_FLAG for part in _OTHER_SPACE.split(token)):
            return "space"
    n = _norm(token)
    if n == LAUNCH_FLAG:
        return "case" if token.lower() == LAUNCH_FLAG else "width"
    if _FLAG_BODY in n:
        bare = n.strip("\"'")
        if bare != LAUNCH_FLAG and bare.lstrip("-+") == _FLAG_BODY:
            return "prefix"  # 少了减号、写成 -- 或 +
        return "glued"  # 加了引号，或者和别的选项连在一起
    body = n.strip("\"'").lstrip("-+")
    if len(body) >= 12 and difflib.SequenceMatcher(None, body, _FLAG_BODY).ratio() >= 0.8:
        return "typo"  # 比如 -gamestateintergration
    return None


def check_flag(options: str | None) -> dict:
    """检查启动选项（或游戏进程的命令行）里有没有一字不差地写上 -gamestateintegration。
    返回 {"ok", "problem", "found"}：problem 是 None（写对了）、"missing"（没写）或 FLAG_PROBLEMS 里的一种，
    found 是写错的那一段。"""
    tokens = [t for t in _ASCII_SEP.split((options or "").strip()) if t]
    if LAUNCH_FLAG in tokens:
        return {"ok": True, "problem": None, "found": LAUNCH_FLAG}
    order = list(FLAG_PROBLEMS)
    best = None
    for tok in tokens:
        prob = _token_problem(tok)
        if prob and (best is None or order.index(prob) < order.index(best[0])):
            best = (prob, tok)
    if best:
        return {"ok": False, "problem": best[0], "found": best[1]}
    return {"ok": False, "problem": "missing", "found": None}


def account_label(account: str) -> str:
    """Steam 账号只显示后 4 位（和 Steam 好友代码的末尾一样，自己认得出来，发日志给别人也不暴露整串）。"""
    account = str(account or "")
    return "…" + account[-4:] if len(account) > 4 else account


def flag_hint(chk: dict, where: str = "Steam 启动选项") -> str:
    """把 check_flag 的结果说成一句话。"""
    if chk.get("problem") == "missing":
        return f"{where}里没有 {LAUNCH_FLAG}。"
    reason = FLAG_PROBLEMS.get(chk.get("problem"), "写法不对")
    return (f"{where}里写的是「{chk.get('found')}」，{reason}，游戏认不出。"
            f"要写成 {LAUNCH_FLAG}（英文半角，和别的选项之间用空格隔开）。")


def launch_hints(launch: list[dict], generic: bool = True) -> list[str]:
    """Steam 设置里没读到正确的启动选项时的提示；有一个账号写对了、或者一个账号都没读到时返回空。
    写错了的给出具体错在哪；generic=False 时不加「没找到」那条笼统的提示。"""
    if not launch or any(x.get("has_flag") for x in launch):
        return []
    wrong = [x for x in launch if (x.get("flag") or {}).get("problem") not in (None, "missing")]
    if wrong:
        multi = len(launch) > 1
        return [flag_hint(x["flag"], f"Steam 账号 {account_label(x['account'])} 的启动选项" if multi
                          else "Steam 启动选项") for x in wrong]
    if not generic:
        return []
    return [f"Steam 设置里没找到 {LAUNCH_FLAG}：Steam 库 → 右键 Dota 2 →「属性」→「启动选项」里加上它。"
            "刚改完的话 Steam 可能还没写进设置文件，过一会儿或重启 Steam 再看；进游戏后圆标变绿就说明没问题。"]


_LAUNCH_CACHE: dict[str, tuple] = {}  # 设置文件 → ((修改时间, 大小), 读出的结果)，没变就不重新解析


def _read_launch(path: str) -> dict | None:
    try:
        data = kv.load_file(path)
    except OSError:
        return None
    apps = _get_ci(data, "UserLocalConfigStore", "Software", "Valve", "Steam", "apps")
    app = _get_ci(apps, "570") if isinstance(apps, dict) else None
    if not isinstance(app, dict):
        return None
    opts = _get_ci(app, "LaunchOptions") or ""
    opts = opts if isinstance(opts, str) else ""
    chk = check_flag(opts)
    account = os.path.basename(os.path.dirname(os.path.dirname(path)))
    return {"account": account, "options": opts, "has_flag": chk["ok"], "flag": chk}


def launch_options(extra_paths=()) -> list[dict]:
    """读取各 Steam 账号给 Dota 2 设置的启动选项（只读）。
    extra_paths：另外要读的设置文件，比如实际启动了 Dota 2 的那个 Steam 的（装了两个 Steam 时可能不是注册表里那个）。"""
    out, seen = [], set()
    for path in list(paths.steam_localconfigs()) + list(extra_paths):
        key = os.path.normcase(os.path.abspath(path))
        if key in seen:
            continue
        seen.add(key)
        try:
            st = os.stat(path)
        except OSError:
            continue
        sig = (st.st_mtime_ns, st.st_size)
        cached = _LAUNCH_CACHE.get(key)
        if cached and cached[0] == sig:
            entry = cached[1]
        else:
            entry = _read_launch(path)
            _LAUNCH_CACHE[key] = (sig, entry)
        if entry:
            out.append(dict(entry))
    return out
