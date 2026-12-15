"""成就进度记录（data/progress.json）。

  - 自动：开着助手玩迷乱奇境时，身上出现「打造古董」成就计入的古董，就记为已打造。
  - 手动：在详情页勾选已完成的成就，或补记以前打造过的古董。
  - 纪念品：「收集所有纪念品」计入的纪念品。选纪念品时读屏确认图标右上角没有「新」感叹号（游戏服务器已经记过）
    就自动记为已收集（how = auto_badge）；也可以在详情页手动勾选 / 取消（how = manual）。
  - 英雄：「使用所有英雄在木偶王或更高难度下击败科里奥克奇」计入的 31 位英雄。GSI 不给当前难度，所以只能手动记
    （详情页点英雄卡片，或者一局打完后点「标记本局英雄已通木偶王+」），绝不按普通通关自动勾选。
  - 推导：「打造一件古董」「打造22件不同的古董」「收集所有纪念品」「全英雄木偶王+」「完成所有成就」按上面的记录自动判定。

游戏服务器上的真实进度读不到，所以这里只是助手自己的记录。按 Steam 账号分开保存
（GSI 数据里带账号 ID）；还没收到过账号 ID 时记在 default 下。
"""
from __future__ import annotations

import json
import os
import threading
import time

from . import achievements as ach

FILE_VERSION = 1  # 新增的字段都是可选的，旧文件照常读（缺的按空记录补上）
DEFAULT_PROFILE = "default"
PROFILE_KEYS = ("antiques", "done", "souvenirs", "heroes")


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Progress:
    def __init__(self, path: str, defs: dict | None, items: dict, name_of=None, log=print, pools: dict | None = None,
                 hero_name_of=None):
        self.path = path
        self.defs = (defs or {}).get("list") or []
        self.ids = [a["id"] for a in self.defs]
        self.items = items
        self.name_of = name_of or (lambda n: (items.get(n) or {}).get("cn") or n)
        self.log = log
        # 「打造古董」成就计入的古董；定义文件读不出来时退回到活动自定义的全部古董
        self.antiques: list[str] = list((defs or {}).get("antiques") or [])
        self.antique_list_known = bool(self.antiques)
        if not self.antiques:
            self.antiques = sorted(n for n, it in items.items() if it.get("kind") == "antique" and it.get("custom"))
        all_def = next((a for a in self.defs if a["id"] == ach.ANTIQUE_ALL), None)
        self.target = (all_def or {}).get("target") or min(22, len(self.antiques))
        # 「收集所有纪念品」计入的纪念品；旧版 gamedata.json 没有这份清单时按商店池 / 全部纪念品现推
        self.souvenirs: list[str] = list((defs or {}).get("souvenirs") or [])
        self.souvenir_source = (defs or {}).get("souvenir_source") or ("vdata" if self.souvenirs else None)
        if not self.souvenirs:
            self.souvenirs, self.souvenir_source = ach.souvenir_list(items, pools)
        self.souvenir_list_known = self.souvenir_source in ("vdata", "pools") and bool(self.souvenirs)
        self._souvenir_set = set(self.souvenirs)
        # 「全英雄木偶王+」计入的英雄；旧版 gamedata.json 没有时按商店池现推
        self.heroes: list[str] = list((defs or {}).get("heroes") or []) or ach.hero_list(pools)
        self._hero_set = set(self.heroes)
        self.hero_name_of = hero_name_of or (lambda n: (n or "").replace("npc_dota_hero_", ""))
        rule = (defs or {}).get("hero_rule") or {}
        self.hero_min_ascension = rule.get("min_ascension") if isinstance(rule.get("min_ascension"), int) \
            else ach.PUPPET_KING
        self.lock = threading.Lock()
        self.data = self._load()

    # ---------------------------------------------------------------- 存取
    def _load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict) or not isinstance(data.get("profiles"), dict):
            data = {"version": FILE_VERSION, "current": None, "profiles": {}}
        for prof in data["profiles"].values():
            for key in PROFILE_KEYS:
                if not isinstance(prof.get(key), dict):
                    prof[key] = {}
        return data

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    def _profile(self) -> dict:
        key = self.data.get("current") or DEFAULT_PROFILE
        prof = self.data["profiles"].setdefault(key, {})
        for k in PROFILE_KEYS:
            prof.setdefault(k, {})
        return prof

    # ---------------------------------------------------------------- 更新
    def observe(self, payload: dict, bag: list[str]) -> list[str]:
        """处理一份 GSI 数据。返回新记下的古董（可能为空）。"""
        player = payload.get("player") if isinstance(payload.get("player"), dict) else {}
        account = str(player.get("accountid") or "").strip() or None
        new: list[str] = []
        with self.lock:
            changed = False
            if account and account != self.data.get("current"):
                profiles = self.data["profiles"]
                # 第一次认出账号时，把之前（还没收到账号 ID 时）手动记的内容归到这个账号下
                if self.data.get("current") in (None, DEFAULT_PROFILE) and account not in profiles \
                        and DEFAULT_PROFILE in profiles:
                    profiles[account] = profiles.pop(DEFAULT_PROFILE)
                self.data["current"] = account
                changed = True
            prof = self._profile()
            for name in bag:
                if name in self.antiques and name not in prof["antiques"]:
                    prof["antiques"][name] = {"how": "auto", "at": _now()}
                    new.append(name)
            if new or changed:
                self._save_quietly()
        for name in new:
            self.log(f"成就记录：已打造 {self.name_of(name)}")
        return new

    def set_antique(self, name: str, crafted: bool) -> bool:
        if name not in self.antiques:
            return False
        with self.lock:
            prof = self._profile()
            if crafted:
                prof["antiques"].setdefault(name, {"how": "manual", "at": _now()})
            else:
                prof["antiques"].pop(name, None)
            self._save_quietly()
        return True

    def note_souvenirs(self, names, how: str = "auto_badge") -> list[str]:
        """读屏确认这些纪念品游戏里已经收集过（没有「新」感叹号）：还没记的记下来，返回新记下的。
        只增不减：手动勾过的不改来源，读屏误差也绝不会取消已有的勾选。"""
        new: list[str] = []
        with self.lock:
            prof = self._profile()
            for n in names:
                if n in self._souvenir_set and n not in prof["souvenirs"]:
                    prof["souvenirs"][n] = {"how": how, "at": _now()}
                    new.append(n)
            if new:
                self._save_quietly()
        for n in new:
            self.log(f"成就记录：已收集纪念品 {self.name_of(n)}（读屏确认没有「新」标记）")
        return new

    def set_souvenir(self, name: str, collected: bool) -> bool:
        """详情页手动勾选 / 取消一件纪念品。"""
        if name not in self._souvenir_set:
            return False
        with self.lock:
            prof = self._profile()
            if collected:
                prof["souvenirs"].setdefault(name, {"how": "manual", "at": _now()})
            else:
                prof["souvenirs"].pop(name, None)
            self._save_quietly()
        return True

    def set_hero(self, npc: str, done: bool) -> bool:
        """手动记 / 取消某个英雄已在木偶王或更高难度下击败科里奥克奇。npc 带 _dc 后缀也认。"""
        npc = ach.base_hero(npc)
        if npc not in self._hero_set:
            return False
        with self.lock:
            prof = self._profile()
            if done:
                prof["heroes"].setdefault(npc, {"how": "manual", "at": _now()})
            else:
                prof["heroes"].pop(npc, None)
            self._save_quietly()
        if done:
            self.log(f"成就记录：{self.hero_name_of(npc)} 已通关木偶王+")
        return True

    def hero_status(self, npc: str | None) -> dict | None:
        """当前英雄在「全英雄木偶王+」里的状态：{npc, cn, counted, done}；没有英雄时 None。"""
        base = ach.base_hero(npc)
        if not base:
            return None
        with self.lock:
            done = base in self._profile()["heroes"]
        return {"npc": base, "cn": self.hero_name_of(base), "counted": base in self._hero_set, "done": done}

    def set_done(self, aid: str, done: bool) -> bool:
        if aid not in self.ids:
            return False
        with self.lock:
            prof = self._profile()
            if done:
                prof["done"][aid] = True
            else:
                prof["done"].pop(aid, None)
            self._save_quietly()
        return True

    def _save_quietly(self) -> None:
        try:
            self._save()
        except OSError as e:
            self.log(f"[警告] 保存成就记录失败：{e}")

    # ---------------------------------------------------------------- 查询
    def summary(self) -> dict:
        with self.lock:
            prof = self._profile()
            crafted = {n: v for n, v in prof["antiques"].items() if n in self.antiques}
            collected = {n: dict(v) for n, v in prof["souvenirs"].items() if n in self._souvenir_set}
            beaten = {n: dict(v) for n, v in prof["heroes"].items() if n in self._hero_set}
            manual = dict(prof["done"])
            account = self.data.get("current")
        count = len(crafted)
        auto = {ach.ANTIQUE_ONE: count >= 1, ach.ANTIQUE_ALL: count >= self.target}
        sv_count = len(collected)
        if self.souvenirs:
            auto[ach.SOUVENIR_ALL] = sv_count >= len(self.souvenirs)
        if self.heroes:
            auto[ach.HERO_ALL] = len(beaten) >= len(self.heroes)
        done = {}
        for a in self.defs:
            if a["id"] != ach.ALL:
                done[a["id"]] = bool(manual.get(a["id"])) or auto.get(a["id"], False)
        others_done = bool(done) and all(done.values())
        auto[ach.ALL] = others_done
        if ach.ALL in self.ids:
            done[ach.ALL] = bool(manual.get(ach.ALL)) or others_done
        rows = [{
            "id": a["id"], "cn": a["cn"], "note": a.get("note", ""), "secret": a.get("secret", False),
            "done": done.get(a["id"], False), "auto": auto.get(a["id"], False),
            "auto_kind": a["id"] in auto,
        } for a in self.defs]
        return {
            "account": account,
            "done_count": sum(1 for r in rows if r["done"]),
            "total": len(rows),
            "antiques": {
                "target": self.target,
                "count": count,
                "total": len(self.antiques),
                "list_known": self.antique_list_known,
                "complete": done.get(ach.ANTIQUE_ALL, count >= self.target),
                "items": [{"name": n, "cn": self.name_of(n), "crafted": n in crafted,
                           "how": (crafted.get(n) or {}).get("how")} for n in self.antiques],
            },
            "souvenirs": {
                "count": sv_count,
                "total": len(self.souvenirs),
                "list_known": self.souvenir_list_known,
                "source": self.souvenir_source,
                "complete": done.get(ach.SOUVENIR_ALL, bool(self.souvenirs) and sv_count >= len(self.souvenirs)),
                "items": [{"name": n, "cn": self.name_of(n), "collected": n in collected,
                           "how": (collected.get(n) or {}).get("how"), "at": (collected.get(n) or {}).get("at")}
                          for n in self.souvenirs],
            },
            "heroes": {
                "count": len(beaten),
                "total": len(self.heroes),
                "min_ascension": self.hero_min_ascension,
                "complete": done.get(ach.HERO_ALL, bool(self.heroes) and len(beaten) >= len(self.heroes)),
                "items": [{"npc": n, "cn": self.hero_name_of(n), "done": n in beaten,
                           "how": (beaten.get(n) or {}).get("how"), "at": (beaten.get(n) or {}).get("at")}
                          for n in self.heroes],
            },
            "achievements": rows,
        }

    def pending_souvenirs(self) -> set[str]:
        """还没收集、选了能推进「收集所有纪念品」的纪念品；成就已完成时为空。"""
        s = self.summary()["souvenirs"]
        if s["complete"]:
            return set()
        return {it["name"] for it in s["items"] if not it["collected"]}

    def pending_antiques(self) -> set[str]:
        """还没打造过、做出来能让「打造古董」成就 +1 的古董；成就已完成时为空。"""
        s = self.summary()["antiques"]
        if s["complete"]:
            return set()
        return {it["name"] for it in s["items"] if not it["crafted"]}
