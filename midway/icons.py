"""物品图标：按需从游戏文件解码成 PNG，缓存到 data/icons/<游戏版本>/。线程安全。"""
from __future__ import annotations

import os
import re
import threading

from . import kv3, paths, vtex
from .vpk import VPK

NAME_RE = re.compile(r"^(item|npc_dota_hero)_[a-z0-9_]+$")  # 物品图标，以及活动英雄的小头像
MAX_HEIGHT = 128


class IconStore:
    def __init__(self, dota_dir: str | None, items: dict, version: str = "", root: str | None = None,
                 heroes: dict | None = None):
        self.items = items
        # 英雄头像（gamedata heroes[npc].icon，「全英雄木偶王+」面板用）和物品图标走同一套解码、缓存
        self.heroes = {k: v for k, v in (heroes or {}).items() if isinstance(v, dict) and v.get("icon")}
        gp = paths.game_paths(dota_dir) if dota_dir else {}
        self.main_vpk = gp.get("main_vpk")
        self.addon = gp.get("addon")
        safe = re.sub(r"[^\w.-]", "_", version or "unknown")
        self.dir = os.path.join(root or os.path.join(paths.DATA_DIR, "icons"), safe)
        self._vpk: VPK | None = None
        self._lock = threading.Lock()
        self._failed: set = set()

    def _entry(self, name: str) -> dict:
        return (self.heroes.get(name) if name.startswith("npc_dota_hero_") else self.items.get(name)) or {}

    def has(self, name: str) -> bool:
        return bool(self._entry(name).get("icon"))

    def png(self, name: str, height: int = 0) -> bytes | None:
        """返回 PNG 字节；height 为 0 时是原尺寸（88×64），否则按高度等比缩放。拿不到时返回 None。"""
        if not NAME_RE.match(name or "") or not self.has(name):
            return None
        h = max(0, min(int(height or 0), MAX_HEIGHT))
        path = os.path.join(self.dir, f"{name}.png" if not h else f"{name}_{h}.png")
        data = self._read_file(path)
        if data is not None:
            return data
        with self._lock:
            data = self._read_file(path)
            if data is not None or (name, h) in self._failed:
                return data
            try:
                w, hh, rgba = vtex.decode(self._source_bytes(self._entry(name)["icon"]))
                if w == 0:  # 内嵌 PNG，原样返回
                    data = rgba
                else:
                    if h:
                        w, hh, rgba = vtex.resize(w, hh, rgba, h)
                    data = vtex.to_png(w, hh, rgba)
            except (OSError, KeyError, ValueError, kv3.KV3Error, vtex.VTexError):
                self._failed.add((name, h))
                return None
            try:
                os.makedirs(self.dir, exist_ok=True)
                tmp = path + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, path)
            except OSError:
                pass  # 缓存写不进去也不影响使用
            return data

    @staticmethod
    def _read_file(path: str) -> bytes | None:
        try:
            with open(path, "rb") as f:
                return f.read()
        except OSError:
            return None

    def _source_bytes(self, src: str) -> bytes:
        kind, _, rel = src.partition(":")
        if kind == "vpk":
            if not self.main_vpk:
                raise OSError("找不到游戏 VPK")
            if self._vpk is None:
                self._vpk = VPK(self.main_vpk)
            return self._vpk.read(rel)
        if kind == "addon":
            if not self.addon:
                raise OSError("找不到活动目录")
            full = os.path.normpath(os.path.join(self.addon, *rel.split("/")))
            if not full.startswith(os.path.normpath(self.addon) + os.sep):
                raise OSError("图标路径越界")
            with open(full, "rb") as f:
                return f.read()
        raise KeyError(src)
