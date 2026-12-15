"""关注列表（data/watchlist.json）：每个英雄单独保存，最近关注的排在最前面。

详情页的星标和悬浮面板里右键物品名都会改这里；建议计算时，关注的物品不管进度多少都单独列出，
它们的缺件排在购物清单最前面。
"""
from __future__ import annotations

import json
import os
import re
import threading

MAX_PER_HERO = 12
_HERO = re.compile(r"^[a-z0-9_]{1,64}$")
_ITEM = re.compile(r"^item_[a-z0-9_]{1,80}$")


class Watchlist:
    def __init__(self, path: str, log=print):
        self.path = path
        self.log = log
        self.lock = threading.Lock()
        self.heroes: dict[str, list[str]] = self._load()

    def _load(self) -> dict[str, list[str]]:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {}
        heroes = data.get("heroes") if isinstance(data, dict) else None
        out = {}
        for h, items in (heroes.items() if isinstance(heroes, dict) else ()):
            if isinstance(h, str) and _HERO.match(h) and isinstance(items, list):
                clean = list(dict.fromkeys(x for x in items if isinstance(x, str) and _ITEM.match(x)))
                if clean:
                    out[h] = clean[:MAX_PER_HERO]
        return out

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "heroes": self.heroes}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    def get(self, hero: str | None) -> list[str]:
        with self.lock:
            return list(self.heroes.get(hero or "", []))

    def set(self, hero: str, item: str, on: bool) -> bool:
        """加入（排到最前）或取消关注。参数不合法或保存失败时返回 False。"""
        if not (isinstance(hero, str) and _HERO.match(hero) and isinstance(item, str) and _ITEM.match(item)):
            return False
        with self.lock:
            lst = [x for x in self.heroes.get(hero, []) if x != item]
            if on:
                lst = [item] + lst[:MAX_PER_HERO - 1]
            if lst:
                self.heroes[hero] = lst
            else:
                self.heroes.pop(hero, None)
            try:
                self._save()
            except OSError as e:
                self.log(f"保存关注列表失败：{e}")
                return False
        return True

    def set_many(self, hero: str, items: list[str], replace: bool = False) -> bool:
        """一次收藏一整套装备（按给的顺序排在最前面）。replace=True：把这个英雄原来的收藏换成这套；
        否则只把还没收藏的加进去。超出每个英雄的上限时挤掉最早收藏的。参数不合法或保存失败返回 False。"""
        if not (isinstance(hero, str) and _HERO.match(hero) and isinstance(items, list)
                and all(isinstance(x, str) and _ITEM.match(x) for x in items)):
            return False
        items = list(dict.fromkeys(items))
        with self.lock:
            old = self.heroes.get(hero, [])
            # 替换：就是这套；追加：已经收藏的保持原来的位置，新加的排在最前面
            lst = items if replace else [x for x in items if x not in old] + old
            lst = lst[:MAX_PER_HERO]
            if lst:
                self.heroes[hero] = lst
            else:
                self.heroes.pop(hero, None)
            try:
                self._save()
            except OSError as e:
                self.log(f"保存关注列表失败：{e}")
                return False
        return True
