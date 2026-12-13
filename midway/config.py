"""本地配置 data/config.json：GSI 令牌、端口、悬浮图标位置等。"""
from __future__ import annotations

import json
import os

from . import gsi, paths

DEFAULT_PORT = 3010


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
