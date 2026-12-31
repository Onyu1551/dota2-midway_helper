"""本地配置 data/config.json：GSI 令牌、端口、悬浮图标位置等。"""
from __future__ import annotations

import json
import math
import os

from . import gsi, paths

DEFAULT_PORT = 3010
# 悬浮窗大小（cfg["floater"]["float_scale"]）：玩家自己调的倍率，乘在系统 DPI 缩放上。
# 圆标、面板、文字、图标、行距全部按这个倍率等比缩放
FLOAT_SCALE_DEFAULT = 1.0
FLOAT_SCALE_MIN = 0.8
FLOAT_SCALE_MAX = 1.5
FLOAT_SCALE_STEP = 0.05  # 详情页滑块和面板上 Ctrl+滚轮 每次调 5%
# 悬浮窗不透明度（cfg["floater"]["float_opacity"]）：作用于悬浮面板、悬停数值卡片和悬浮圆标；
# 游戏里的商店框和选取率角标始终不透明。最低 40%，再低文字就认不出来了
FLOAT_OPACITY_DEFAULT = 1.0
FLOAT_OPACITY_MIN = 0.4
FLOAT_OPACITY_MAX = 1.0
FLOAT_OPACITY_STEP = 0.05
# 悬浮窗设置（cfg["floater"]）里默认打开的开关：商店画框、选纪念品时在游戏里显示难度 5+ 选取率角标、
# 买装备时在游戏商店里给主商品和限时特惠装备贴通关局选取率角标、神秘洗牌亮牌自动追踪。四个开关各管各的
FLOATER_DEFAULTS = {"shop_marks": True, "souvenir_hints": True, "shop_pick_hints": True, "shuffle_auto": True}


def floater_flag(section: dict | None, key: str) -> bool:
    """悬浮窗设置里的一个开关；没设置过时用 FLOATER_DEFAULTS 里的默认值（其他开关默认关）。"""
    return bool((section or {}).get(key, FLOATER_DEFAULTS.get(key, False)))


def _clamp(value, lo: float, hi: float) -> float | None:
    """限制到 lo ~ hi，保留两位小数；不是数字（含布尔值、NaN、无穷大）时返回 None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if not math.isfinite(value):
        return None
    return round(max(lo, min(value, hi)), 2)


def clamp_float_scale(value) -> float | None:
    """把悬浮窗大小限制到 FLOAT_SCALE_MIN ~ FLOAT_SCALE_MAX，保留两位小数。
    不是数字（含布尔值、NaN、无穷大）时返回 None。"""
    return _clamp(value, FLOAT_SCALE_MIN, FLOAT_SCALE_MAX)


def clamp_float_opacity(value) -> float | None:
    """把悬浮窗不透明度限制到 FLOAT_OPACITY_MIN ~ FLOAT_OPACITY_MAX，保留两位小数。不是数字时返回 None。"""
    return _clamp(value, FLOAT_OPACITY_MIN, FLOAT_OPACITY_MAX)


def float_opacity(section: dict | None) -> float:
    """悬浮窗设置里保存的不透明度；没设置过或写坏了时用默认值（完全不透明），超出范围的按边界算。"""
    v = clamp_float_opacity((section or {}).get("float_opacity", FLOAT_OPACITY_DEFAULT))
    return FLOAT_OPACITY_DEFAULT if v is None else v


def float_scale(section: dict | None) -> float:
    """悬浮窗设置里保存的悬浮窗大小；没设置过或写坏了时用默认值，超出范围的按边界算。"""
    v = clamp_float_scale((section or {}).get("float_scale", FLOAT_SCALE_DEFAULT))
    return FLOAT_SCALE_DEFAULT if v is None else v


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
