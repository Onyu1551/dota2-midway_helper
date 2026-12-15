"""从本机 Dota 2 游戏文件提取迷乱奇境用到的物品、配方、价格和中英文名称。

数据来源（全部是游戏自带的文件）：
  - game/dota/pak01_dir.vpk 内的 scripts/npc/items.txt（原版物品与配方）
  - game/dota/pak01_dir.vpk 内的 resource/localization/abilities_*.txt（原版物品名称）
  - game/dota/pak01_dir.vpk 内的 scripts/dark_carnival_game_mode*.vdata_c（二进制 KV3：英雄商店池、商店规则）
  - game/dota_addons/dark_carnival/scripts/npc/*.txt（活动的古董、配方覆盖、纪念品、强化）
  - game/dota_addons/dark_carnival/resource/addon_*.txt（活动物品名称）
"""
from __future__ import annotations

import json
import os
import re
import time

from . import achievements, itemstats, kv, kv3, paths
from .vpk import VPK

SCHEMA = 7  # 3：成就定义；4：物品图标位置和实际数值；5：英雄商店池、商店规则、纪念品说明、物品栏合成标记；
# 6：「收集所有纪念品」计入清单（achievements.souvenirs）、纪念品禁用标记；7：活动英雄中文名和头像

ADDON_ITEM_FILES = [
    "npc_items_custom.txt",
]
RELIC_FILE = "npc_items_relics.txt"
POOL_VDATA = "scripts/dark_carnival_game_mode_item_pool.vdata_c"
MODE_VDATA = "scripts/dark_carnival_game_mode.vdata_c"
# 商店刷新权重（游戏字段名 → 这里用的短名）。具体怎么组合由服务器决定，看不到，这里只取数值做提示。
SHOP_WEIGHT_KEYS = {
    "upgrade": "m_flShopUpgradeItemWeightMultiplier",  # 能用上你已有配件的物品
    "antique_upgrade_effect": "m_flAntiqueUpgradeItemWeightEffectiveness",  # 上一条对古董的生效比例
    "completable": "m_flCompletableRecipeWeightMultiplier",  # 配件已齐、能从物品栏合成的物品
    "antique_completable": "m_flExcludedInCraftablesCompletableRecipeWeightMultiplier",  # 配件已齐的古董
    "antique": "m_flAntiqueWeightMultiplier",  # 古董的基础权重
    "not_affordable": "m_flNotAffordableWeightMultiplier",  # 买不起
    "not_affordable_reroll": "m_flNotAffordableRerollWeightMultiplier",  # 买不起（手动刷新时）
    "seen_not_bought": "m_flAlreadySeenNotBoughtWeightMultiplier",  # 出现过但没买
    "skipped_affordable": "m_flSkippedAffordableItemsWeightMultiplier",  # 买得起却跳过
    "low_cost_upgrade": "m_flLowCostUpgradedItemWeightMultiplier",  # 很便宜的升级
    "low_cost_pct": "m_flLowCostThresholdPercentage",  # 「很便宜」= 低于当前金钱的这个百分比
}
# 这些文件只取顶层物品名（用于识别纪念品/强化并显示中文名）
ADDON_NAME_ONLY_FILES = {
    "npc_items_relics.txt": "souvenir",
    "npc_items_affixes.txt": "augment",
    "npc_items_souvenir_affixes.txt": "augment",
    "npc_items_affixes_event_npcs.txt": "augment",
}
_TOP_ITEM = re.compile(r'^\t"(item_[A-Za-z0-9_]+)"\s*$', re.M)


def _int(v, default=0) -> int:
    try:
        return int(float(str(v).strip()))
    except (TypeError, ValueError):
        return default


def _section(d: dict, name: str) -> dict:
    for k, v in d.items():
        if k.lower() == name.lower() and isinstance(v, dict):
            return v
    return {}


def _merge_items(base: dict, override: dict) -> None:
    """按物品合并：已有物品逐个顶层键覆盖，新物品直接加入。
    AbilityValues 按数值逐个合并（活动覆盖文件常常只改其中一两个值）。"""
    for name, body in override.items():
        if not name.startswith("item_") or not isinstance(body, dict):
            continue
        if isinstance(base.get(name), dict):
            merged = dict(base[name])
            for k, v in body.items():
                old = merged.get(k)
                if k == "AbilityValues" and isinstance(old, dict) and isinstance(v, dict):
                    vals = dict(old)
                    for vk, vv in v.items():
                        if isinstance(vals.get(vk), dict) and isinstance(vv, dict):
                            vals[vk] = {**vals[vk], **vv}
                        elif isinstance(vals.get(vk), dict) and not isinstance(vv, dict):
                            vals[vk] = {**vals[vk], "value": vv}
                        else:
                            vals[vk] = vv
                    merged[k] = vals
                else:
                    merged[k] = v
            base[name] = merged
        else:
            base[name] = body


ICON_SUFFIXES = ("_png.vtex_c", "_psd.vtex_c", ".vtex_c")


def _icon_source(name: str, body: dict, vpk: VPK, addon_images: set[str]) -> str | None:
    """物品图标在游戏文件里的位置：'vpk:<路径>' 或 'addon:<路径>'。"""
    tex = str(body.get("AbilityTextureName") or "").strip().replace("\\", "/")
    tex = tex[5:] if tex.startswith("item_") else tex
    cands = [tex] if tex else []
    cands.append(name[5:] if name.startswith("item_") else name)
    if name.startswith("item_recipe"):
        cands.append("recipe")
    for c in dict.fromkeys(c.lower() for c in cands if c):
        for suf in ICON_SUFFIXES:
            p = f"panorama/images/items/{c}{suf}"
            if p in vpk:
                return "vpk:" + p
            if p in addon_images:
                return "addon:" + p
    return None


def _vec_names(obj) -> list[str]:
    v = obj.get("m_vecItemNames") if isinstance(obj, dict) else None
    return [x for x in v if isinstance(x, str) and x.startswith("item_")] if isinstance(v, list) else []


def _read_pools(vpk: VPK, log=print) -> dict:
    """英雄商店池：常规装备、古董、纪念品主池和补充池。读不出来时返回空，调用方改用图鉴。"""
    try:
        root = kv3.resource_parse(vpk.read(POOL_VDATA))
    except (KeyError, OSError, kv3.KV3Error) as e:
        log(f"[提示] 读取游戏里的英雄商店池失败（{e}），改用图鉴数据。")
        return {}
    heroes = {}
    for hid, h in (root.items() if isinstance(root, dict) else ()):
        npc = h.get("m_sHeroName") if isinstance(h, dict) else None
        if not isinstance(npc, str) or not npc.startswith("npc_dota_hero_"):
            continue
        heroes[hid] = {"npc": npc, "items": _vec_names(h.get("m_Items")), "antiques": _vec_names(h.get("m_Antiques")),
                       "souvenirs": _vec_names(h.get("m_Souvenirs")),
                       "flex_souvenirs": _vec_names(h.get("m_FlexSouvenirPool"))}
    return heroes


def _read_shop(vpk: VPK, log=print) -> dict:
    """商店规则：栏位数、刷新权重、限时特惠池。读不出来时返回空，相关提示不显示。"""
    try:
        root = kv3.resource_parse(vpk.read(MODE_VDATA))
    except (KeyError, OSError, kv3.KV3Error) as e:
        log(f"[提示] 读取游戏里的商店规则失败（{e}），不显示刷新权重和限时特惠。")
        return {}
    mode = next((v for v in root.values() if isinstance(v, dict) and "m_nShopMaxItems" in v), None) \
        if isinstance(root, dict) else None
    if not mode:
        return {}

    def num(key):
        v = mode.get(key)
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    upgrades = {}
    for item, v in (mode.get("m_mapLimitedTimeOfferUpgrades") or {}).items():
        m = v.get("m_mapHeroToUpgrade") if isinstance(v, dict) else None
        if isinstance(m, dict):
            upgrades[item] = {h: u for h, u in m.items() if isinstance(u, str) and u.startswith("item_")}
    slot_weights = {k.replace("EDarkCarnivalLimitedTimeSlotType_", "").lower(): v
                    for k, v in (mode.get("m_mapLimitedTimeSlotTypeToWeight") or {}).items()
                    if isinstance(v, (int, float)) and not isinstance(v, bool)}
    return {
        "slots": num("m_nShopMaxItems"),
        "weights": {k: num(src) for k, src in SHOP_WEIGHT_KEYS.items() if num(src) is not None},
        "discounted_items": num("m_nNumDiscountedItems"),
        "discount_pct": num("m_flPriceDiscount"),
        "limited": {
            "items": _vec_names(mode.get("m_LimitedTimeOfferItems")),
            "count": num("m_nNumLimitedTimeOffers"),
            "discount_pct": num("m_flLimitedTimeOfferPriceDiscount"),
            "max_cost_pct_of_gold": num("m_flLimitedTimeOfferMaxCostPercentOfGold"),
            "late_min_cost": num("m_nLimitedTimeOfferLateRoundMinItemCost"),
            "slot_weights": slot_weights,
            "upgrades": upgrades,
        },
    }


def _load_loc(vpk: VPK | None, vpk_paths: list[str], loose_paths: list[str]) -> dict:
    tokens: dict = {}
    for p in vpk_paths:
        if vpk and p in vpk:
            tokens.update(kv.tokens_section(kv.loads(vpk.read_text(p))))
    for p in loose_paths:
        if os.path.isfile(p):
            tokens.update(kv.tokens_section(kv.load_file(p)))
    return tokens


def build(dota_dir: str | None = None, log=print) -> dict:
    dota_dir = dota_dir or paths.dota_dir()
    if not dota_dir:
        raise FileNotFoundError("找不到 Dota 2 安装目录，可设置环境变量 DOTA_DIR 指向 'dota 2 beta' 文件夹")
    gp = paths.game_paths(dota_dir)
    addon = gp["addon"]
    npc_dir = os.path.join(addon, "scripts", "npc")
    if not os.path.isdir(npc_dir):
        raise FileNotFoundError(f"找不到迷乱奇境活动文件：{npc_dir}（请先在游戏里进入一次活动让它下载）")

    vpk = VPK(gp["main_vpk"])

    # ---- 物品 KV ----
    items_kv = _section(kv.loads(vpk.read_text("scripts/npc/items.txt")), "DOTAAbilities")
    raw: dict = {k: v for k, v in items_kv.items() if k.startswith("item_") and isinstance(v, dict)}
    custom_names: set[str] = set()
    override_path = os.path.join(npc_dir, "npc_abilities_override.txt")
    if os.path.isfile(override_path):
        _merge_items(raw, _section(kv.load_file(override_path), "DOTAAbilities"))
    for fn in ADDON_ITEM_FILES:
        p = os.path.join(npc_dir, fn)
        if os.path.isfile(p):
            sec = _section(kv.load_file(p), "DOTAAbilities")
            custom_names.update(k for k in sec if k.startswith("item_"))
            _merge_items(raw, sec)

    # 纪念品要显示说明，单独完整解析（强化文件很大，只取名字）
    relic_path = os.path.join(npc_dir, RELIC_FILE)
    relic_bodies = {k: v for k, v in _section(kv.load_file(relic_path), "DOTAAbilities").items()
                    if k.startswith("item_") and isinstance(v, dict)} if os.path.isfile(relic_path) else {}

    name_only: dict[str, str] = {}
    for fn, kind in ADDON_NAME_ONLY_FILES.items():
        p = os.path.join(npc_dir, fn)
        if os.path.isfile(p):
            with open(p, "rb") as f:
                text = kv.decode_bytes(f.read())
            for m in _TOP_ITEM.finditer(text):
                name_only.setdefault(m.group(1), kind)

    # ---- 本地化 ----
    res = os.path.join(addon, "resource")
    loc = {}
    for lang in ("english", "schinese"):
        loc[lang] = _load_loc(
            vpk,
            [f"resource/localization/abilities_{lang}.txt",
             f"resource/localization/dark_carnival_game_mode_{lang}.txt"],
            [os.path.join(res, f"addon_{lang}.txt")],
        )
    # 英雄名：dota_*.txt 里没有 npc_dota_hero_xxx 直接对应的名字键，借用雕像名键（与英雄名一致）作兜底，
    # 正常情况下优先用图鉴数据里的英雄中文名。
    hero_loc = {}
    for lang in ("english", "schinese"):
        p = f"resource/localization/dota_{lang}.txt"
        toks = kv.tokens_section(kv.loads(vpk.read_text(p))) if p in vpk else {}
        prefix = "dota_statue_name_model_"
        hero_loc[lang] = {"npc_dota_hero_" + k[len(prefix):]: v for k, v in toks.items() if k.startswith(prefix)}

    def names(item: str) -> tuple[str, str]:
        key = f"dota_tooltip_ability_{item.lower()}"
        # 新版本地化里有些物品名的键带「:n」后缀
        en = loc["english"].get(key) or loc["english"].get(key + ":n", "")
        cn = loc["schinese"].get(key) or loc["schinese"].get(key + ":n", "") or en
        return cn, en

    # ---- 图标与数值 ----
    img_root = os.path.join(addon, "panorama", "images")
    addon_images = set()
    for dirpath, _, files in os.walk(img_root):
        for fn in files:
            rel = os.path.relpath(os.path.join(dirpath, fn), addon).replace("\\", "/").lower()
            addon_images.add(rel)
    variables = itemstats.variables_from(loc["schinese"])

    # ---- 配方 ----
    recipes: dict[str, list] = {}
    for name, body in raw.items():
        if str(body.get("ItemRecipe", "0")).strip() != "1":
            continue
        result = str(body.get("ItemResult", "")).strip()
        reqs = body.get("ItemRequirements")
        if not result or not isinstance(reqs, dict):
            continue
        scroll = _int(body.get("ItemCost"))
        for _, route in sorted(reqs.items()):
            parts = [p.strip() for p in str(route).split(";") if p.strip()]
            if parts:
                recipes.setdefault(result, []).append({"parts": parts, "scroll": scroll, "recipe_item": name})

    # ---- 汇总 ----
    out_items: dict[str, dict] = {}
    for name, body in raw.items():
        cn, en = names(name)
        if str(body.get("ItemRecipe", "0")).strip() == "1":
            # 配方（卷轴）本身也保留：达贡/死灵书升级时配方会作为组件出现
            out_items[name] = {"cn": cn, "en": en, "cost": _int(body.get("ItemCost")), "kind": "recipe",
                               "purchasable": True, "custom": name in custom_names, "recipes": [], "into": [],
                               "icon": _icon_source(name, body, vpk, addon_images)}
            continue
        kind = "antique" if str(body.get("IsAntique", "0")).strip() == "1" else "item"
        out_items[name] = {
            "cn": cn,
            "en": en,
            "cost": _int(body.get("ItemCost")),
            "kind": kind,
            "purchasable": str(body.get("ItemPurchasable", "1")).strip() != "0",
            "custom": name in custom_names,
            # 游戏教程：「只要拥有所需的组件，大多数物品都可以合成」——标了这个的（全部古董）不能从物品栏合成，
            # 配件齐了也要等商店刷出它才能打造
            "exclude_craft": str(body.get("ExcludeInCraftables", "0")).strip() == "1",
            "recipes": recipes.get(name, []),
            "into": [],
            "icon": _icon_source(name, body, vpk, addon_images),
            "stats": itemstats.build(name, body, loc["schinese"], variables),
        }
    for name, kind in name_only.items():
        if name not in out_items:
            cn, en = names(name)
            entry = {"cn": cn, "en": en, "cost": 0, "kind": kind, "purchasable": False,
                     "custom": True, "recipes": [], "into": []}
            body = relic_bodies.get(name) if kind == "souvenir" else None
            if body:
                entry["icon"] = _icon_source(name, body, vpk, addon_images)
                entry["stats"] = itemstats.build(name, body, loc["schinese"], variables)
                if str(body.get("RelicDisabled", "0")).strip() == "1":
                    entry["disabled"] = True  # 游戏里停用的纪念品（不进商店池，不计入「收集所有纪念品」）
            out_items[name] = entry
    for result, rs in recipes.items():
        for r in rs:
            for part in r["parts"]:
                part = part.rstrip("*")
                if part in out_items and result not in out_items[part]["into"]:
                    out_items[part]["into"].append(result)

    pools = _read_pools(vpk, log)
    heroes = {}
    for k in set(hero_loc["english"]) | set(hero_loc["schinese"]):
        en = hero_loc["english"].get(k, "")
        heroes[k] = {"cn": hero_loc["schinese"].get(k, "") or en, "en": en}
    # 活动的可用英雄（商店池里的 31 位）：abilities_*.txt 里有「npc_dota_hero_xxx:n」形式的英雄名，
    # 头像用游戏自带的小图标 panorama/images/heroes/icons/<npc>_png.vtex_c（「全英雄木偶王+」面板用）
    for npc in achievements.hero_list(pools):
        h = heroes.setdefault(npc, {"cn": "", "en": ""})
        en = loc["english"].get(npc + ":n") or loc["english"].get(npc) or h["en"]
        h["en"] = en
        h["cn"] = loc["schinese"].get(npc + ":n") or loc["schinese"].get(npc) or h["cn"] or en
        icon = f"panorama/images/heroes/icons/{npc}_png.vtex_c"
        if icon in vpk:
            h["icon"] = "vpk:" + icon

    steam_inf = os.path.join(dota_dir, "game", "dota", "steam.inf")
    version = ""
    if os.path.isfile(steam_inf):
        m = re.search(r"ClientVersion=(\S+)", open(steam_inf, encoding="utf-8", errors="replace").read())
        version = m.group(1) if m else ""

    return {
        "schema": SCHEMA,
        "built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "game": {
            "dota_dir": dota_dir,
            "client_version": version,
            "fingerprint": source_fingerprint(dota_dir),
        },
        "items": out_items,
        "heroes": heroes,
        "pools": pools,
        "shop": _read_shop(vpk, log),
        "achievements": achievements.build(vpk, loc["schinese"], loc["english"], out_items, log=log, pools=pools),
    }


def source_fingerprint(dota_dir: str) -> dict:
    gp = paths.game_paths(dota_dir)
    npc = os.path.join(gp["addon"], "scripts", "npc")
    # 活动对原版物品数值的改动在 npc_abilities_override.txt 里，只改它的小更新也要重新提取
    files = [gp["main_vpk"]] + [os.path.join(npc, f) for f in
                                ADDON_ITEM_FILES + ["npc_abilities_override.txt", RELIC_FILE]]
    files.append(os.path.join(gp["addon"], "resource", "addon_schinese.txt"))
    return {os.path.basename(f): int(os.path.getmtime(f)) for f in files if os.path.isfile(f)}


def load_or_build(force: bool = False, log=print) -> dict:
    dota = paths.dota_dir()
    if not force and os.path.isfile(paths.GAMEDATA_JSON):
        with open(paths.GAMEDATA_JSON, encoding="utf-8") as f:
            data = json.load(f)
        stale = data.get("schema") != SCHEMA
        if dota and not stale:
            stale = data.get("game", {}).get("fingerprint") != source_fingerprint(dota)
        if not stale or not dota:
            return data
        log("检测到游戏文件有更新（或助手升级），正在重新提取物品数据…")
    data = build(dota, log=log)
    os.makedirs(paths.DATA_DIR, exist_ok=True)
    with open(paths.GAMEDATA_JSON, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    n_anti = sum(1 for it in data["items"].values() if it["kind"] == "antique")
    log(f"物品数据已生成：{len(data['items'])} 件物品，其中古董 {n_anti} 件 → {paths.GAMEDATA_JSON}")
    return data
