"""本地配置 data/config.json：GSI 令牌、端口、悬浮图标位置等。"""
from __future__ import annotations

import json
import os

from . import gsi, paths

DEFAULT_PORT = 3010
# 悬浮窗设置（cfg["floater"]）里默认打开的开关：商店画框、选纪念品时在游戏里显示难度 5+ 选取率角标、
# 买装备时在游戏商店里给主商品和限时特惠装备贴通关局选取率角标。三个开关各管各的
FLOATER_DEFAULTS = {"shop_marks": True, "souvenir_hints": True, "shop_pick_hints": True}


def floater_flag(section: dict | None, key: str) -> bool:
    """悬浮窗设置里的一个开关；没设置过时用 FLOATER_DEFAULTS 里的默认值（其他开关默认关）。"""
    return bool((section or {}).get(key, FLOATER_DEFAULTS.get(key, False)))


def load() -> dict:
    try:
        with open(paths.CONFIG_JSON, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def save(cfg: dict) -> None:
    os.makedirs(paths.DATA_DIR, exist_ok=True)
    tmp = paths.CONFIG_JSON + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, paths.CONFIG_JSON)


def ensure(port: int | None = None) -> dict:
    """读取配置，缺令牌/端口时补上；指定了新端口时改写。"""
    cfg = load()
    changed = False
    if not cfg.get("token"):
        cfg["token"], changed = gsi.new_token(), True
    if not cfg.get("port"):
        cfg["port"], changed = DEFAULT_PORT, True
    if port and port != cfg["port"]:
        cfg["port"], changed = port, True
    if changed:
        save(cfg)
    return cfg
