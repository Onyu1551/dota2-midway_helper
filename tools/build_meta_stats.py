"""从原始样本重新生成 midway/meta_stats.json（选取率参考数据）。维护者用，助手运行时不需要。

用法：python tools/build_meta_stats.py <样本目录> [--out midway/meta_stats.json]
样本目录里要有：
  dc_5000_matches.json  Steam GetMatchHistoryBySequenceNum 拉到的迷乱奇境对局（取 match_seq_num 最大的 5,000 局）
  mm_library.json       Midway of Madness /api/library 的公开构筑列表
  mm_details.json       每个构筑的详情（/api/publications/<id>，含每件装备上镶嵌的强化）
物品 / 英雄的数字 ID 从本机 Dota 2 游戏文件里读（data/gamedata.json 里记着游戏目录）；
物品分类、商店池用 data/gamedata.json，技能强化 id 用 data/tujian.json。只用标准库。
每位英雄的高难通关路线（难度 6+ 优先的最多 5 套构筑）用 tools/update_meta_stats.py 的 attach_builds 提炼，口径和每日云端更新一致。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from midway import kv, metastats, paths  # noqa: E402
from midway.vpk import VPK  # noqa: E402

MATCHES = 5000
HIGH = 5  # 难度 5（木偶王）及以上
IGNORE_ITEM_IDS = {0, 12422}  # 空槽、纪念品激活器占位
AFFIX = "item_dark_carnival_affix_"
TZ = datetime.timezone(datetime.timedelta(hours=8))


def _collect(node, items: dict, heroes: dict, pairs: bool = False) -> None:
    """只认 "ID" / "HeroID" 字段，以及 npc_ability_ids*.txt 里的 "item_x" "数字" 键值对。"""
    if not isinstance(node, dict):
        return
    for k, v in node.items():
        if isinstance(v, dict):
            if k.startswith("item_") and "ID" in v:
                try:
                    items[int(str(v["ID"]).strip())] = k
                except ValueError:
                    pass
            if k.startswith("npc_dota_hero_") and "HeroID" in v:
                try:
                    heroes.setdefault(int(str(v["HeroID"]).strip()), k)
                except ValueError:
                    pass
            _collect(v, items, heroes, pairs)
        elif pairs and isinstance(v, str) and k.strip().startswith("item_") and v.strip().isdigit():
            items[int(v.strip())] = k.strip()


def id_maps(dota: str) -> tuple[dict, dict]:
    items: dict[int, str] = {}
    heroes: dict[int, str] = {}
    vpk = VPK(os.path.join(dota, "game", "dota", "pak01_dir.vpk"))
    addon = os.path.join(dota, "game", "dota_addons", "dark_carnival", "scripts", "npc")
    _collect(kv.loads(kv.decode_bytes(vpk.read("scripts/npc/npc_ability_ids.txt"))), items, heroes, pairs=True)
    ids_custom = os.path.join(addon, "npc_ability_ids_custom.txt")
    if os.path.isfile(ids_custom):
        _collect(kv.load_file(ids_custom), items, heroes, pairs=True)
    # 新版本每个英雄单独一个文件（npc_heroes.txt 只剩 #base 列表）；先读原版英雄，活动里的 _dc 英雄不覆盖
    hero_files = sorted(p for p in vpk.find("scripts/npc/heroes/") if p.endswith(".txt"))
    for f in hero_files + ["scripts/npc/npc_heroes.txt", "scripts/npc/items.txt"]:
        _collect(kv.loads(kv.decode_bytes(vpk.read(f))), items, heroes)
    for fname in sorted(os.listdir(addon)):
        if fname.endswith(".txt") and fname != "npc_ability_ids_custom.txt":
            try:
                _collect(kv.load_file(os.path.join(addon, fname)), items, heroes)
            except (OSError, ValueError) as e:
                print("跳过", fname, e)
    return items, heroes


def steam_runs(path: str, item_ids: dict, hero_ids: dict) -> tuple[list, dict]:
    with open(path, encoding="utf-8") as f:
        cache = json.load(f)
    matches = sorted(cache["matches"].values(), key=lambda m: m["match_seq_num"], reverse=True)[:MATCHES]
    runs, unknown = [], {"items": set(), "heroes": set()}
    for m in matches:
        win = bool(m.get("radiant_win"))
        for p in m["players"]:
            hid = p.get("hero_id", 0)
            if not hid:
                continue
            npc = hero_ids.get(hid)
            if not npc:
                unknown["heroes"].add(hid)
                continue
            names = set()
            for i in range(6):
                iid = p.get(f"item_{i}", 0)
                if iid in IGNORE_ITEM_IDS:
                    continue
                n = item_ids.get(iid)
                if n:
                    names.add(n)
                else:
                    unknown["items"].add(iid)
            runs.append({"npc": npc, "win": win, "items": names})
    st = [m["start_time"] for m in matches]
    en = [m["start_time"] + m["duration"] for m in matches]
    info = {"matches": len(matches), "match_wins": sum(bool(m.get("radiant_win")) for m in matches),
            "from": _date(min(st)), "to": _date(max(en)), "unknown": {k: sorted(v) for k, v in unknown.items()}}
    return runs, info


def community_builds(lib_path: str, det_path: str, short_to_npc: dict) -> tuple[list, dict]:
    with open(lib_path, encoding="utf-8") as f:
        lib = json.load(f)
    with open(det_path, encoding="utf-8") as f:
        det = json.load(f)
    builds, total = [], 0
    for e in lib["matches"]:
        total += 1
        b = e["build"]
        if (e.get("difficulty") or 0) < HIGH:
            continue
        d = det.get(e["publication"]["id"]) or {}
        slot = d.get("slot", b.get("slot"))
        me = next((p for p in d.get("players") or [] if p.get("slot") == slot), None)
        augs = set()
        for it in (me or {}).get("items") or []:
            for a in it.get("affixes") or []:
                if not a["name"].startswith(AFFIX + "eldritch_"):  # 邪异（负面）词缀不算
                    augs.add(a["name"])
        npc = short_to_npc.get(b["hero"]) or "npc_dota_hero_" + b["hero"]
        builds.append({"npc": npc, "souvenirs": set(b.get("souvenirs") or []), "augments": augs})
    return builds, {"builds": total, "as_of": lib.get("asOf")}


def _date(t: int) -> str:
    return datetime.datetime.fromtimestamp(t, TZ).strftime("%Y-%m-%d")


def main() -> int:
    ap = argparse.ArgumentParser(description="生成 midway/meta_stats.json")
    ap.add_argument("src", help="原始样本所在目录")
    ap.add_argument("--out", default=paths.META_STATS_JSON)
    args = ap.parse_args()
    with open(paths.GAMEDATA_JSON, encoding="utf-8") as f:
        gd = json.load(f)
    with open(paths.TUJIAN_JSON, encoding="utf-8") as f:
        tj = json.load(f)
    dota = paths.dota_dir() or gd["game"]["dota_dir"]
    item_ids, hero_ids = id_maps(dota)
    runs, st = steam_runs(os.path.join(args.src, "dc_5000_matches.json"), item_ids, hero_ids)
    builds, cm = community_builds(os.path.join(args.src, "mm_library.json"), os.path.join(args.src, "mm_details.json"),
                                  {h["id"]: h["npc"] for h in tj["heroes"]})
    wins = sum(r["win"] for r in runs)
    meta = {
        "sampled": st["to"],
        "steam": {"source": "Steam Web API GetMatchHistoryBySequenceNum", "matches": st["matches"],
                  "players": len(runs), "win_players": wins, "match_wins": st["match_wins"],
                  "clear_rate": round(st["match_wins"] / st["matches"] * 100, 1), "from": st["from"], "to": st["to"],
                  "slots": "item_0~item_5 主装备槽"},
        "community": {"source": "Midway of Madness", "builds": len(builds), "all_builds": cm["builds"],
                      "min_difficulty": HIGH, "heroes": len({b["npc"] for b in builds}), "as_of": cm["as_of"],
                      "note": "玩家公开的胜利构筑"},
        "generated": datetime.datetime.now(TZ).strftime("%Y-%m-%d"),
    }
    now = datetime.datetime.now(TZ)  # 和每日热更新的数据一样记精确的生成时间：助手按它判断内置版和下载的哪份更新
    meta.update(generated=now.strftime("%Y-%m-%d"), date=now.strftime("%Y-%m-%d"),
                generated_at=now.isoformat(timespec="seconds"))
    data = metastats.summarize(runs, builds, gd, tj, meta)
    # 高难通关路线（heroes[npc].slug / n6 / builds）：和每日云端更新共用 tools/update_meta_stats.py 的提炼规则
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import update_meta_stats  # noqa: E402

    with open(os.path.join(args.src, "mm_library.json"), encoding="utf-8") as f:
        lib = json.load(f)
    with open(os.path.join(args.src, "mm_details.json"), encoding="utf-8") as f:
        det = json.load(f)
    det.pop("_failed", None)
    routes = update_meta_stats.attach_builds(data, lib, det, {"gamedata": gd, "tujian": tj,
                                                              "short_to_npc": {h["id"]: h["npc"] for h in tj["heroes"]}})
    text = metastats.dumps(data)
    json.loads(text)
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print(f"Steam {st['matches']} 局 {len(runs)} 人次，通关率 {meta['steam']['clear_rate']}%；"
          f"未知物品 ID {len(st['unknown']['items'])} 个，未知英雄 ID {len(st['unknown']['heroes'])} 个")
    print(f"社区 难度≥{HIGH} 构筑 {len(builds)} 条，英雄 {meta['community']['heroes']} 位（全部 {cm['builds']} 条）")
    print(f"高难通关路线：{routes['heroes']} 位英雄有构筑（难度 6+ 的 {routes['heroes6']} 位），共 {routes['builds']} 套")
    print(f"写入 {args.out}（{len(text.encode('utf-8')) / 1024:.1f} KB）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
