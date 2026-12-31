"""选取率参考数据：生成、读取、降级、和 advisor / server 的对接，以及内置数据和 tujian.json / gamedata.json 的匹配覆盖率。"""
import json
import os
import tempfile
import unittest

from midway import advisor, metastats, paths, server
from tests.test_advisor import TUJIAN, game_rules_data, state

STAT = "item_dark_carnival_affix_item_stat_bonus"
QDMG = "item_dark_carnival_affix_x_q_dmg"
RCD = "item_dark_carnival_affix_x_r_cd"
META = {"sampled": "2026-12-14",
        "steam": {"matches": 3, "players": 6, "clear_rate": 66.7, "from": "2026-12-14", "to": "2026-12-14"},
        "community": {"source": "Midway of Madness", "builds": 4, "min_difficulty": 5, "heroes": 2, "as_of": "2026-12-14"}}


def toy_runs():
    x, y = "npc_dota_hero_x", "npc_dota_hero_y"
    return [
        {"npc": x, "win": True, "items": {"item_d", "item_c"}},
        {"npc": x, "win": True, "items": {"item_d"}},
        {"npc": x, "win": False, "items": {"item_apex", "item_a"}},  # 甲 是便宜的配件，不算装备
        {"npc": x, "win": False, "items": set()},
        {"npc": y, "win": True, "items": {"item_cloak", "item_d"}},
        {"npc": y, "win": False, "items": {"item_cloak"}},
    ]


def toy_builds():
    x, y = "npc_dota_hero_x", "npc_dota_hero_y"
    return [
        {"npc": x, "souvenirs": {"item_relic_a"}, "augments": {QDMG, STAT}},
        {"npc": x, "souvenirs": {"item_relic_a", "item_relic_b"}, "augments": {QDMG}},
        {"npc": x, "souvenirs": set(), "augments": {STAT, "item_dark_carnival_affix_event_npc_glass_cannon"}},
        {"npc": y, "souvenirs": {"item_relic_b"}, "augments": {STAT}},
    ]


def toy_stats() -> metastats.MetaStats:
    data = metastats.summarize(toy_runs(), toy_builds(), game_rules_data(), TUJIAN, dict(META), min_picks=1,
                               min_generic=1)
    return metastats.MetaStats(json.loads(metastats.dumps(data)))  # 经过一次落盘格式


class SummarizeTest(unittest.TestCase):
    def setUp(self):
        self.ms = toy_stats()

    def test_hero_rates(self):
        h = self.ms.hero("npc_dota_hero_x_dc")  # 活动英雄名带 _dc 也能对上
        self.assertEqual((h["n"], h["clear"], h["n5"]), (4, 50.0, 3))
        self.assertEqual(h["share"], round(4 / 6 * 100, 1))
        self.assertEqual(h["match_rate"], round(4 / 3 * 100, 1))  # 一局最多 4 人，所以可以超过 100%
        self.assertTrue(h["low_sample"])
        self.assertIsNone(self.ms.hero("npc_dota_hero_nobody"))

    def test_item_rates_per_hero_and_pool_zero(self):
        d = self.ms.item("npc_dota_hero_x", "item_d")
        self.assertEqual((d["win_pct"], d["all_pct"], d["n"], d["hero_n"], d["scope"]), (100.0, 50.0, 2, 4, "hero"))
        c = self.ms.item("npc_dota_hero_x", "item_c")
        self.assertEqual((c["win_pct"], c["all_pct"], c["n"]), (50.0, 25.0, 1))
        # 商店池里没人带的古董：列出来，选取率 0，而不是退回全英雄
        v = self.ms.item("npc_dota_hero_x", "item_vambrace")
        self.assertEqual((v["win_pct"], v["n"], v["scope"]), (0.0, 0, "hero"))
        self.assertIsNone(self.ms.item("npc_dota_hero_x", "item_a"))  # 配件不统计

    def test_item_falls_back_to_global_pool_rate(self):
        # 英雄乙的池里没有 丁古董、样本里也只带过 1 次（min_picks=1 时会列出）；换个没人带过的看退回
        g = self.ms.item("npc_dota_hero_y", "item_apex")
        self.assertEqual(g["scope"], "global")
        self.assertEqual(g["basis"], "pool")  # 分母是商店池里有它的人次（英雄甲的 4 人次）
        self.assertEqual((g["n"], g["sample"], g["all_pct"]), (1, 4, 25.0))
        self.assertEqual(self.ms.item(None, "item_d")["scope"], "global")

    def test_community_rates(self):
        s = self.ms.souvenir("npc_dota_hero_x", "item_relic_a")
        self.assertEqual((s["n5_pct"], s["n"], s["hero_n"], s["scope"]), (66.7, 2, 3, "hero"))
        zero = self.ms.souvenir("npc_dota_hero_y", "item_relic_a")
        self.assertEqual((zero["n5_pct"], zero["n"], zero["hero_n"]), (0.0, 0, 1))
        a = self.ms.augment("npc_dota_hero_x", QDMG)
        self.assertEqual((a["n5_pct"], a["n"]), (66.7, 2))
        self.assertEqual(self.ms.augment("npc_dota_hero_x", RCD)["n"], 0)
        g = self.ms.generic_augment(STAT)
        self.assertEqual((g["n5_pct"], g["n"], g["sample"]), (75.0, 3, 4))
        self.assertIsNone(self.ms.generic_augment(QDMG))  # 英雄技能强化不进通用列表
        self.assertIsNotNone(self.ms.generic_augment("item_dark_carnival_affix_event_npc_glass_cannon"))

    def test_info(self):
        info = self.ms.info()
        self.assertEqual(info["steam"]["matches"], 3)
        self.assertEqual(info["community"]["builds"], 4)
        self.assertEqual(info["sampled"], "2026-12-14")


class LoadTest(unittest.TestCase):
    def test_missing_broken_or_wrong_schema_degrades_silently(self):
        with tempfile.TemporaryDirectory() as d:
            logs = []
            ms = metastats.load(os.path.join(d, "nope.json"), log=logs.append)
            self.assertFalse(ms)
            self.assertEqual(logs, [])  # 文件缺失不提示
            bad = os.path.join(d, "bad.json")
            with open(bad, "w", encoding="utf-8") as f:
                f.write("{坏掉")
            self.assertFalse(metastats.load(bad, log=logs.append))
            self.assertEqual(len(logs), 1)
            old = os.path.join(d, "old.json")
            with open(old, "w", encoding="utf-8") as f:
                json.dump({"schema": 99, "heroes": {"npc_dota_hero_x": {}}}, f)
            self.assertFalse(metastats.load(old))
        empty = metastats.MetaStats()
        for q in (empty.info(), empty.hero("npc_dota_hero_x"), empty.item("npc_dota_hero_x", "item_d"),
                  empty.souvenir("npc_dota_hero_x", "item_relic_a"), empty.augment("npc_dota_hero_x", QDMG),
                  empty.generic_augment(STAT)):
            self.assertIsNone(q)

    def test_bundled_file_is_found_and_small(self):
        self.assertEqual(paths.META_STATS_JSON, os.path.join(paths.RESOURCE_DIR, "midway", "meta_stats.json"))
        self.assertLess(os.path.getsize(paths.META_STATS_JSON), 260 * 1024)  # 含 31 位英雄各最多 5 套高难路线
        ms = metastats.load(paths.META_STATS_JSON)  # 只看内置版（本机 data/ 里可能有热更新下载的）
        self.assertTrue(ms)
        info = ms.info()
        self.assertEqual((info["steam"]["matches"], info["steam"]["players"], info["steam"]["clear_rate"]),
                         (5000, 19988, 34.8))
        self.assertEqual((info["community"]["builds"], info["community"]["min_difficulty"],
                          info["community"]["heroes"]), (1122, 5, 31))
        self.assertEqual(ms.generic_augment("item_dark_carnival_affix_support_all")["n5_pct"], 70.7)  # 强化增幅
        self.assertEqual(ms.generic_augment(STAT)["n5_pct"], 50.3)  # 物品基础属性
        self.assertEqual(len(ms.heroes), 31)


class AdvisorPickTest(unittest.TestCase):
    def setUp(self):
        self.cat = advisor.Catalog(game_rules_data(), TUJIAN, toy_stats())

    def test_picks_attached_everywhere(self):
        adv = advisor.analyze(self.cat, state("item_a", "item_b", "item_e", hero="npc_dota_hero_x", gold=99999),
                              watch=["item_vambrace"])
        self.assertEqual(adv["hero"]["meta"]["clear"], 50.0)
        self.assertEqual(adv["meta_stats_info"]["steam"]["matches"], 3)
        pa = {p["name"]: p["pick"] for p in adv["pool_antiques"]}
        self.assertEqual(pa["item_d"]["win_pct"], 100.0)
        self.assertEqual(adv["pool_items"][0]["pick"]["n"], 1)  # item_c
        self.assertEqual(adv["watch"][0]["pick"]["scope"], "hero")
        craft = {e["name"]: e for e in adv["craftable"] + adv["ready"] + adv["near"]}
        self.assertEqual(craft["item_c"]["pick"]["all_pct"], 25.0)
        self.assertEqual(adv["pool_souvenirs"]["main"][0]["pick"]["n5_pct"], 66.7)
        groups = {g["id"]: g for g in adv["augments"]["abilities"]}
        self.assertEqual(groups["x_q"]["augments"][0]["pick"]["n"], 2)
        self.assertEqual(groups["x_r"]["augments"][0]["pick"]["n"], 0)
        self.assertEqual(adv["augments"]["generic"][0]["pick"]["n5_pct"], 75.0)
        self.assertNotIn("pick", TUJIAN["generic_augments"][0])  # 没改到图鉴数据本身
        self.assertIn("pick", adv["limited"]["items"][0])

    def test_without_stats_everything_is_none(self):
        cat = advisor.Catalog(game_rules_data(), TUJIAN)
        adv = advisor.analyze(cat, state("item_a", hero="npc_dota_hero_x"))
        self.assertIsNone(adv["meta_stats_info"])
        self.assertIsNone(adv["hero"]["meta"])
        self.assertTrue(all(p["pick"] is None for p in adv["pool_antiques"]))


class ServerPickTest(unittest.TestCase):
    def test_advice_has_meta_info_and_display_notes(self):
        app = server.App(advisor.Catalog(game_rules_data(), TUJIAN, toy_stats()), "T", log=lambda *a: None)
        app.manual = {"enabled": True, "hero": "hero_x", "gold": 100, "items": ["item_a"]}
        adv = app.advice()
        self.assertEqual(adv["meta_stats_info"]["community"]["builds"], 4)
        self.assertEqual(adv["hero"]["meta"]["n"], 4)
        json.dumps(adv, ensure_ascii=False)
        for mode in ("windowed", "borderless", None):
            app.display_mode = mode
            self.assertFalse(any("显示模式" in n for n in app.advice()["status"]["notes"]), mode)
        app.display_mode = "fullscreen"
        note = next(n for n in app.advice()["status"]["notes"] if "显示模式" in n)
        self.assertIn("独占全屏", note)
        self.assertIn("窗口化", note)

    def test_display_mode_refresh(self):
        logs = []
        app = server.App(advisor.Catalog(game_rules_data(), TUJIAN), "T", log=logs.append)
        self.assertIsNone(app.refresh_display_mode(force=True))  # 没设检测函数：什么都不做
        modes = iter(["windowed", "windowed", "fullscreen"])
        app.display_detect = lambda: next(modes)
        app.display_mode = "borderless"
        v = app.version
        self.assertEqual(app.refresh_display_mode(force=True), "windowed")
        self.assertGreater(app.version, v)
        self.assertEqual(app.refresh_display_mode(), "windowed")  # 10 秒内不重复检测
        self.assertEqual(app.refresh_display_mode(force=True), "windowed")
        self.assertEqual(app.refresh_display_mode(force=True), "fullscreen")
        self.assertTrue(any("窗口化" in x for x in logs))


HAVE_DATA = os.path.isfile(paths.GAMEDATA_JSON) and os.path.isfile(paths.TUJIAN_JSON)


def stats_with_builds(builds, slug="x") -> metastats.MetaStats:
    data = metastats.summarize(toy_runs(), toy_builds(), game_rules_data(), TUJIAN, dict(META), min_picks=1,
                               min_generic=1)
    data["heroes"]["npc_dota_hero_x"].update(slug=slug, n6=7, builds=builds)
    return metastats.MetaStats(json.loads(metastats.dumps(data)))


BUILDS = [
    {"id": "pub7", "diff": 7, "sec": 2511, "items": ["item_d", "item_apex", "item_c", "item_nope"],
     "souvenirs": ["item_relic_a"], "augments": ["x_q_dmg", "item_stat_bonus", "unknown_aug"]},
    {"id": "pub5", "diff": 5, "sec": 2000, "items": ["item_vambrace", "item_cloak"], "souvenirs": [], "augments": [],
     "ally": 1},
    {"id": "bad", "diff": "7", "sec": 1, "items": []},  # 格式不对：跳过
]


class BuildsTest(unittest.TestCase):
    """高难通关路线：advisor 富化每套构筑（中文名、价格、古董、拥有 / 收藏、强化中文标签），旧缓存没有 builds 时降级为空。"""

    def test_enriched_builds_and_url(self):
        ms = stats_with_builds(BUILDS, slug="legion_commander")
        self.assertEqual(len(ms.builds("npc_dota_hero_x_dc")), 2)
        self.assertEqual((ms.slug("npc_dota_hero_x"), ms.n6("npc_dota_hero_x")), ("legion_commander", 7))
        cat = advisor.Catalog(game_rules_data(), TUJIAN, ms)
        adv = advisor.analyze(cat, state("item_d", hero="npc_dota_hero_x"), watch=["item_apex", "item_c"])
        self.assertEqual(adv["hero"]["builds_url"],
                         "https://midwaymadness.org/zh/builds?hero=legion_commander&difficulty=6plus")
        self.assertEqual(adv["hero"]["n6"], 7)
        b, b5 = adv["builds"]
        self.assertEqual((b["id"], b["diff"], b["sec"], b["ally"]), ("pub7", 7, 2511, False))
        self.assertEqual(b["url"], "https://midwaymadness.org/zh/publications/pub7/")
        items = {x["name"]: x for x in b["items"]}
        self.assertEqual(items["item_d"], {"name": "item_d", "cn": "丁古董", "price": 1000, "antique": True,
                                           "owned": True, "watched": False, "known": True})
        self.assertTrue(items["item_apex"]["watched"] and items["item_apex"]["antique"])
        self.assertFalse(items["item_c"]["antique"])
        self.assertFalse(items["item_nope"]["known"])  # 游戏数据里没有的：照常显示名字，但不算进收藏统计
        self.assertEqual((b["watched_count"], b["owned_count"], b["all_watched"]), (2, 1, False))
        self.assertEqual(b["souvenirs"][0]["name"], "item_relic_a")
        self.assertEqual([a["cn"] for a in b["augments"]], ["一技能 · 伤害", "物品基础属性", "unknown_aug"])
        self.assertEqual(b["augments"][0]["id"], QDMG)
        self.assertTrue(b5["ally"])
        adv = advisor.analyze(cat, state(hero="npc_dota_hero_x"), watch=["item_vambrace", "item_cloak"])
        self.assertTrue(adv["builds"][1]["all_watched"])
        json.dumps(adv, ensure_ascii=False)

    def test_old_cache_without_builds_degrades(self):
        ms = toy_stats()  # v1.5.1 时代的数据：没有 slug / n6 / builds
        self.assertEqual(ms.builds("npc_dota_hero_x"), [])
        self.assertEqual((ms.slug("npc_dota_hero_x"), ms.n6("npc_dota_hero_x")), ("x", 0))
        adv = advisor.analyze(advisor.Catalog(game_rules_data(), TUJIAN, ms), state(hero="npc_dota_hero_x"))
        self.assertEqual(adv["builds"], [])
        self.assertEqual(adv["hero"]["builds_url"], "https://midwaymadness.org/zh/builds?hero=x&difficulty=6plus")
        empty = advisor.analyze(advisor.Catalog(game_rules_data(), TUJIAN), state(hero="npc_dota_hero_x"))
        self.assertEqual(empty["builds"], [])  # 完全没有选取率数据
        self.assertEqual(metastats.MetaStats().builds("npc_dota_hero_x"), [])
        nohero = advisor.analyze(advisor.Catalog(game_rules_data(), TUJIAN, ms), state("item_a"))
        self.assertEqual(nohero["builds"], [])
        for broken in ("oops", [1, None], {"x": 1}):  # 缓存里 builds 坏了：不报错
            data = json.loads(json.dumps(ms.data))
            data["heroes"]["npc_dota_hero_x"]["builds"] = broken
            data["heroes"]["npc_dota_hero_x"]["slug"] = 5
            m2 = metastats.MetaStats(data)
            self.assertEqual(m2.builds("npc_dota_hero_x"), [])
            self.assertEqual(m2.slug("npc_dota_hero_x"), "x")


@unittest.skipUnless(HAVE_DATA, "需要 data/gamedata.json 和 data/tujian.json")
class CoverageTest(unittest.TestCase):
    """内置数据和本机图鉴 / 游戏数据能不能对上：技能强化 id、英雄、商店池里的装备古董、纪念品。"""

    @classmethod
    def setUpClass(cls):
        with open(paths.GAMEDATA_JSON, encoding="utf-8") as f:
            cls.gd = json.load(f)
        with open(paths.TUJIAN_JSON, encoding="utf-8") as f:
            cls.tj = json.load(f)
        cls.ms = metastats.load(paths.META_STATS_JSON)

    def test_every_tujian_hero_and_augment_matches(self):
        seen = total = 0
        for h in self.tj["heroes"]:
            self.assertIsNotNone(self.ms.hero(h["npc"]), h["npc"])
            for a in h["augments"]:
                p = self.ms.augment(h["npc"], a["id"])
                self.assertEqual(p["scope"], "hero", a["id"])  # 每个英雄都有社区构筑，不会是空值
                total += 1
                seen += p["n"] > 0
        self.assertGreaterEqual(seen / total, 0.9)  # 九成以上的技能强化在高难构筑里出现过
        stored = {a for h in self.ms.heroes.values() for a in h["augments"]}
        ids = {metastats._short(a["id"]) for h in self.tj["heroes"] for a in h["augments"]}
        # 游戏热修下架个别旧强化后，内置快照可能比本机最新图鉴多出极少数已退环境条目，仍能抓出映射大面积失配
        extra = stored - ids
        self.assertLessEqual(len(extra), max(5, len(ids) // 50), extra)
        for g in self.tj["generic_augments"]:
            self.assertIsNotNone(self.ms.generic_augment(g["id"]), g["id"])

    def test_pool_items_and_souvenirs_have_hero_rates(self):
        cat = advisor.Catalog(self.gd, self.tj, self.ms)
        for hid, pool in self.gd["pools"].items():
            for n in pool["items"] + pool["antiques"]:
                p = self.ms.item(pool["npc"], n)
                self.assertEqual(p and p["scope"], "hero", (hid, n))
            for n in pool["souvenirs"] + pool["flex_souvenirs"]:
                self.assertEqual(self.ms.souvenir(pool["npc"], n)["scope"], "hero", (hid, n))
            adv = advisor.analyze(cat, state(hero=pool["npc"]))
            self.assertTrue(all(p["pick"] for p in adv["pool_antiques"] + adv["pool_items"]))
        for n in self.ms.data["global"]["antiques"]:
            self.assertEqual(self.gd["items"][n]["kind"], "antique", n)


if __name__ == "__main__":
    unittest.main()
