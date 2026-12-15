"""tools/update_meta_stats.py（每日云端更新）和 .github/workflows/update-meta-stats.yml。全部离线：网络请求都是假的。

用真实样本试跑：设置环境变量 MIDWAY_SCRATCH_STATS 指向放着 dc_5000_matches.json、mm_library.json、mm_details.json 的目录，
会离线重新生成一遍，要求 0 个未知物品 / 英雄，且和内置的 midway/meta_stats.json 内容（除生成时间外）完全一致。"""
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from unittest import mock

from midway import metastats, paths

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import update_meta_stats as U  # noqa: E402

WORKFLOW = os.path.join(ROOT, ".github", "workflows", "update-meta-stats.yml")
SCRATCH = os.environ.get("MIDWAY_SCRATCH_STATS", "")
REF = U.load_static()
RULES = U.rules_from_static(REF)
T0 = 1_797_000_000


def synth_matches(n: int, seq0: int = 1000) -> list:
    """n 局假对局：每局 4 人，轮流用 31 位英雄，各带自己商店池里的 1 件古董 + 1 件常规成品。"""
    name_to_id = {v: int(k) for k, v in REF["item_id_to_name"].items()}
    npc_to_id = {}
    for k, v in sorted(REF["hero_id_to_npc"].items(), key=lambda x: int(x[0])):
        npc_to_id.setdefault(v, int(k))
    heroes = RULES["heroes"]
    out = []
    for i in range(n):
        players = []
        for j in range(4):
            npc = heroes[(i * 4 + j) % len(heroes)]
            pool = REF["hero_pools"][npc]
            items = [name_to_id[x] for x in (pool["antiques"][:1] + pool["items"][(i % 3):(i % 3) + 1]) if x in name_to_id]
            players.append({"hero_id": npc_to_id[npc], **{f"item_{s}": (items[s] if s < len(items) else 0) for s in range(6)}})
        out.append({"match_id": 9_000 + i, "match_seq_num": seq0 + i, "radiant_win": i % 3 == 0,
                    "start_time": T0 + i * 10, "duration": 1800, "players": players})
    return sorted(out, key=lambda m: m["match_seq_num"], reverse=True)


def synth_mm(n: int) -> tuple[dict, dict]:
    heroes = RULES["heroes"]
    aug = REF["tujian_augments"]
    lib, det = {"asOf": "2026-12-15", "matches": []}, {}
    for i in range(n):
        npc = heroes[i % len(heroes)]
        pool = REF["hero_pools"][npc]
        pid = f"pub{i:04d}"
        lib["matches"].append({"difficulty": 5 + i % 2, "publication": {"id": pid},
                               "build": {"hero": pool["id"], "slot": 0, "souvenirs": pool["souvenirs"][:2]}})
        affixes = [{"name": metastats.AFFIX + a} for a in aug["heroes"].get(npc, [])[:2]]
        affixes += [{"name": metastats.AFFIX + "eldritch_max_health"}]  # 邪异词缀：不计
        det[pid] = {"difficulty": 5, "won": True, "slot": 0,
                    "players": [{"slot": 0, "hero": pool["id"], "items": [{"name": "item_x", "affixes": affixes}]}]}
    lib["matches"].append({"difficulty": 3, "publication": {"id": "easy"}, "build": {"hero": "axe", "slot": 0}})
    return lib, det


class StaticRefTest(unittest.TestCase):
    def test_static_ref_covers_every_hero(self):
        self.assertEqual(len(REF["hero_pools"]), 31)
        ids = set(REF["hero_id_to_npc"].values())
        for npc, p in REF["hero_pools"].items():
            self.assertIn(npc, ids)
            self.assertTrue(p["cn"] and p["en"] and p["id"], npc)
            self.assertTrue(p["antiques"] and p["items"] and p["souvenirs"], npc)
            self.assertIn(npc, REF["tujian_augments"]["heroes"])
        self.assertTrue(REF["tujian_augments"]["generic"])
        for n in {a for p in REF["hero_pools"].values() for a in p["antiques"]}:
            self.assertEqual(REF["item_meta"][n]["kind"], "antique", n)
        for m in REF["item_meta"].values():
            self.assertEqual(set(m), {"kind", "cost", "has_recipes", "exclude_craft"})

    def test_file_is_deterministic_and_private(self):
        with open(U.STATIC_REF, encoding="utf-8") as f:
            text = f.read()
        self.assertEqual(U.dumps_static(json.loads(text)), text)  # 再导出一次结果不变
        self.assertNotRegex(text, r"(?i)[a-z]:\\\\|/home/|/Users/|steamapps|dota 2 beta|account")

    @unittest.skipUnless(os.path.isfile(paths.GAMEDATA_JSON) and os.path.isfile(paths.TUJIAN_JSON), "需要本机数据")
    def test_matches_local_tujian(self):
        with open(paths.TUJIAN_JSON, encoding="utf-8") as f:
            tj = json.load(f)
        for h in tj["heroes"]:
            self.assertEqual([metastats.AFFIX + a for a in REF["tujian_augments"]["heroes"][h["npc"]]],
                             [a["id"] for a in h["augments"]], h["npc"])
            self.assertEqual(REF["hero_pools"][h["npc"]]["id"], h["id"])
        self.assertEqual([metastats.AFFIX + a for a in REF["tujian_augments"]["generic"]],
                         [g["id"] for g in tj["generic_augments"]])


class BuildTest(unittest.TestCase):
    def test_build_and_check(self):
        lib, det = synth_mm(150)
        data, rep = U.build(synth_matches(520), lib, det, RULES)
        text = U.check(data, RULES)
        back = json.loads(text)
        metastats.validate(back)
        self.assertEqual(len(back["heroes"]), 31)
        self.assertEqual(rep["steam"]["unknown"], {"items": [], "heroes": []})
        m = back["meta"]
        self.assertEqual((m["steam"]["matches"], m["steam"]["players"]), (520, 2080))
        self.assertEqual((m["community"]["builds"], m["community"]["all_builds"], m["community"]["heroes"]), (150, 151, 31))
        self.assertEqual(m["date"], m["generated_at"][:10])
        self.assertRegex(m["generated_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+08:00$")
        self.assertEqual(set(back), {"schema", "meta", "fields", "heroes", "global"})
        ms = metastats.MetaStats(back)
        npc = RULES["heroes"][0]
        ant = REF["hero_pools"][npc]["antiques"][0]
        self.assertEqual(ms.item(npc, ant)["all_pct"], 100.0)  # 每人都带自己池里的第一件古董
        aug0 = REF["tujian_augments"]["heroes"][npc][0]
        self.assertEqual(ms.augment(npc, metastats.AFFIX + aug0)["n5_pct"], 100.0)
        self.assertIsNone(ms.generic_augment(metastats.AFFIX + "eldritch_max_health"))

    def test_check_rejects_small_or_incomplete_samples(self):
        lib, det = synth_mm(150)
        data, _ = U.build(synth_matches(300), lib, det, RULES)
        with self.assertRaisesRegex(ValueError, "500"):
            U.check(data, RULES)
        data, _ = U.build(synth_matches(520), lib, det, RULES)
        data["heroes"].pop(RULES["heroes"][5])
        with self.assertRaisesRegex(ValueError, "英雄"):
            U.check(data, RULES)

    def test_community_fallback(self):
        lib, det = synth_mm(150)
        old, _ = U.build(synth_matches(520), lib, det, RULES)
        for lib2 in (None, synth_mm(10)[0]):  # 网站连不上 / 只拿到很少的构筑
            data, rep = U.build(synth_matches(600, seq0=5000), lib2, det if lib2 else {}, RULES, fallback=old)
            self.assertTrue(rep["community"]["fallback"])
            U.check(data, RULES)
            self.assertEqual(data["meta"]["steam"]["matches"], 600)
            self.assertEqual(data["meta"]["community"]["builds"], 150)
            self.assertIn("沿用", data["meta"]["community"]["note"])
            npc = RULES["heroes"][3]
            for k in ("n5", "souvenirs", "augments"):
                self.assertEqual(data["heroes"][npc][k], old["heroes"][npc][k])
            self.assertEqual(data["global"]["generic_augments"], old["global"]["generic_augments"])

    def test_substantive_and_unchanged(self):
        lib, det = synth_mm(150)
        a, _ = U.build(synth_matches(520), lib, det, RULES)
        b = json.loads(json.dumps(a))
        b["meta"].update(generated_at="2030-01-01T04:00:00+08:00", date="2030-01-01", generated="2030-01-01")
        self.assertEqual(U.substantive(a), U.substantive(b))
        self.assertEqual(U.diff(U.substantive(a), U.substantive(b)), [])
        c = json.loads(json.dumps(b))
        c["meta"]["steam"]["to"] = "2030-01-01"
        self.assertEqual(len(U.diff(U.substantive(a), U.substantive(c))), 1)
        with tempfile.TemporaryDirectory() as d:
            pa, pb, pc = (os.path.join(d, f"{x}.json") for x in "abc")
            for p, v in ((pa, a), (pb, b), (pc, c)):
                with open(p, "w", encoding="utf-8") as f:
                    json.dump(v, f, ensure_ascii=False)
            with mock.patch("sys.stdout", io.StringIO()):
                self.assertEqual(U.main(["--unchanged", pa, pb]), 0)
                self.assertEqual(U.main(["--unchanged", pa, pc]), 1)
                self.assertEqual(U.main(["--unchanged", os.path.join(d, "nope.json"), pc]), 1)


class MainOfflineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        self.dc, self.det, self.out = (os.path.join(d, n) for n in ("dc.json", "mm_details.json", "out.json"))
        lib, det = synth_mm(150)
        with open(self.dc, "w", encoding="utf-8") as f:
            json.dump({"matches": {str(m["match_id"]): m for m in synth_matches(520)}}, f)
        with open(self.det, "w", encoding="utf-8") as f:
            json.dump(dict(det, _failed=[]), f)
        with open(os.path.join(d, "mm_library.json"), "w", encoding="utf-8") as f:
            json.dump(lib, f)

    def run_main(self, *extra):
        with mock.patch("sys.stdout", io.StringIO()) as out:
            code = U.main(["--from-local", self.dc, self.det, "--out", self.out, *extra])
        return code, out.getvalue()

    def test_writes_only_valid_output(self):
        code, text = self.run_main()
        self.assertEqual(code, 0, text)
        with open(self.out, encoding="utf-8") as f:
            good = f.read()
        metastats.validate(json.loads(good))
        # 样本不够：校验失败、非 0 退出，原来的好文件不被覆盖
        code, text = self.run_main("--matches", "100")
        self.assertEqual(code, U.EXIT_INVALID)
        self.assertIn("校验没通过", text)
        with open(self.out, encoding="utf-8") as f:
            self.assertEqual(f.read(), good)
        self.assertEqual(sorted(os.listdir(self.tmp.name)), ["dc.json", "mm_details.json", "mm_library.json", "out.json"])

    def test_dry_run_and_compare(self):
        code, _ = self.run_main()
        os.replace(self.out, self.out + ".first")
        code, text = self.run_main("--dry-run", "--compare", self.out + ".first")
        self.assertEqual(code, 0)
        self.assertIn("内容完全一致", text)
        self.assertFalse(os.path.exists(self.out))

    def test_missing_key_in_online_mode(self):
        with mock.patch.dict(os.environ, {"STEAM_API_KEY": ""}), mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(U.main(["--out", self.out]), U.EXIT_FETCH)
        self.assertIn("STEAM_API_KEY", out.getvalue())
        self.assertFalse(os.path.exists(self.out))


class FakeSteamApi:
    """match_seq_num 每增加 1 晚开始 0.1 秒；偶数 seq 是迷乱奇境（每 10 个里有 1 个 5 人局要被剔除）。"""
    LATEST = 1_000_000
    NOW = 2_000_000_000

    def __init__(self):
        self.calls = 0

    def start(self, s):
        return int(self.NOW - (self.LATEST - s) * 0.1 - 100)

    def match(self, s):
        dc = s % 2 == 0
        return {"match_id": s, "match_seq_num": s, "game_mode": 19 if dc else 4, "lobby_type": 12 if dc else 0,
                "start_time": self.start(s), "duration": 1000, "radiant_win": s % 3 == 0,
                "players": [{"hero_id": 2, "item_0": 1}] * (5 if s % 10 == 0 else 3)}

    def __call__(self, req, timeout=None):
        self.calls += 1
        url = urllib.parse.urlparse(req.full_url)
        q = dict(urllib.parse.parse_qsl(url.query))
        assert q["key"] == "SECRETKEY"
        if url.path.endswith("/GetMatchHistory/v1/"):
            body = {"result": {"matches": [self.match(self.LATEST)]}}
        else:
            s0 = int(q["start_at_match_seq_num"])
            body = {"result": {"matches": [self.match(s) for s in range(s0, min(s0 + 100, self.LATEST + 1))]}}
        return io.BytesIO(json.dumps(body).encode())


class SteamFetchTest(unittest.TestCase):
    def test_skips_last_hour_and_filters(self):
        api = FakeSteamApi()
        steam = U.Steam("SECRETKEY", pause=0, opener=api)
        with mock.patch("sys.stdout", io.StringIO()):
            matches, st = U.fetch_steam(steam, 1000, now=api.NOW)
        self.assertEqual(len(matches), 1000)
        seqs = [m["match_seq_num"] for m in matches]
        self.assertEqual(seqs, sorted(seqs, reverse=True))
        for m in matches:
            self.assertEqual(m["match_seq_num"] % 2, 0)
            self.assertNotEqual(m["match_seq_num"] % 10, 0)  # 5 人局剔除
            self.assertLessEqual(m["start_time"] + m["duration"], api.NOW - U.MIN_AGE)  # 最新约 1 小时跳过
            self.assertEqual(set(m), {"match_id", "match_seq_num", "radiant_win", "start_time", "duration", "players"})
        # 连续：区间里每个合格的 seq 都在
        want = [s for s in range(seqs[-1], seqs[0] + 1) if s % 2 == 0 and s % 10]
        self.assertEqual(sorted(seqs), want)
        self.assertGreater(st["rejected_players"], 0)
        self.assertEqual(st["api_calls"], api.calls)

    def test_key_never_leaks(self):
        def boom(req, timeout=None):
            raise urllib.error.URLError(f"failed {req.full_url}")

        steam = U.Steam("SECRETKEY", retries=2, pause=0, opener=boom)
        with mock.patch.object(U.time, "sleep"), self.assertRaises(U.SteamError) as cm:
            steam.get("GetMatchHistory", matches_requested=1)
        self.assertNotIn("SECRETKEY", str(cm.exception))
        self.assertIn("***", str(cm.exception))

    def test_forbidden_key_fails_fast(self):
        def deny(req, timeout=None):
            raise urllib.error.HTTPError("https://x", 403, "Forbidden", {}, None)

        with self.assertRaisesRegex(U.SteamError, "STEAM_API_KEY"):
            U.Steam("K", pause=0, opener=deny).get("GetMatchHistory")


class FakeMM:
    def __init__(self, robots=b"User-agent: *\nAllow: /\n"):
        self.robots, self.pubs, self.calls, self.down = robots, ["p1", "p2"], [], False

    def __call__(self, req, timeout=None):
        url = urllib.parse.urlparse(req.full_url)
        assert url.netloc == "midwaymadness.org", url.netloc  # 只访问 Midway of Madness，不碰 miluantujian.com
        path = url.path + ("?" + url.query if url.query else "")
        self.calls.append(path)
        if self.down:
            raise urllib.error.URLError("down")
        if path == "/robots.txt":
            return io.BytesIO(self.robots)
        if path == "/api/library?lang=en":
            return io.BytesIO(json.dumps({"asOf": "2026-12-16", "matches": [
                {"difficulty": 5, "publication": {"id": p}, "build": {"hero": "axe", "slot": 0}} for p in self.pubs]}).encode())
        m = re.fullmatch(r"/api/publications/(\w+)\?lang=en", path)
        if m and m.group(1) != "gone":
            return io.BytesIO(json.dumps({"difficulty": 5, "won": True, "publication": {"slot": 0, "id": m.group(1)},
                                          "players": [{"slot": 0, "hero": "axe", "items": [], "extra": "x"}]}).encode())
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)


class MMFetchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = os.path.join(self.tmp.name, "mm", "mm_details.json")
        self.sleeps = []

    def fetch(self, site):
        mm = U.MM(delay=0.2, opener=site, sleep=self.sleeps.append)  # 低于 1 秒的间隔会被抬到 1 秒
        with mock.patch("sys.stdout", io.StringIO()):
            return U.fetch_mm(self.cache, mm)

    def test_incremental_polite_and_cached(self):
        site = FakeMM()
        lib, det, st = self.fetch(site)
        self.assertEqual(sorted(det), ["p1", "p2"])
        self.assertEqual(set(det["p1"]), {"difficulty", "won", "seconds", "slot", "players"})  # 只留需要的字段
        self.assertEqual(st["library"], "fresh")
        self.assertEqual(site.calls[:2], ["/robots.txt", "/api/library?lang=en"])
        self.assertGreaterEqual(len(self.sleeps), len(site.calls) - 1)
        self.assertTrue(all(s >= 0.9 for s in self.sleeps))  # 每次请求至少隔约 1 秒
        # 第二天：只抓新增的
        site.pubs = ["p1", "p2", "p3", "gone"]
        site.calls.clear()
        lib, det, st = self.fetch(site)
        self.assertEqual([c for c in site.calls if c.startswith("/api/publications/")],
                         ["/api/publications/p3?lang=en", "/api/publications/gone?lang=en"])
        self.assertEqual((st["new"], st["failed"]), (1, 1))
        with open(self.cache, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["_failed"], ["gone"])
        # 网站挂了：用缓存的构筑列表和详情，不报错
        site.down = True
        lib, det, st = self.fetch(site)
        self.assertEqual(st["library"], "cache")
        self.assertEqual(len(lib["matches"]), 4)
        self.assertIn("p3", det)

    def test_robots_disallow_and_nothing_cached(self):
        site = FakeMM(robots=b"User-agent: *\nDisallow: /api/\n")
        lib, det, st = self.fetch(site)
        self.assertIsNone(lib)
        self.assertEqual(st["library"], "none")
        self.assertIn("robots", st["error"])
        self.assertEqual(site.calls, ["/robots.txt"])


@unittest.skipUnless(SCRATCH and os.path.isfile(os.path.join(SCRATCH, "dc_5000_matches.json")),
                     "设置 MIDWAY_SCRATCH_STATS 指向原始样本目录时才跑")
class RealSampleDryRunTest(unittest.TestCase):
    def test_reproduces_bundled_file(self):
        with open(os.path.join(SCRATCH, "dc_5000_matches.json"), encoding="utf-8") as f:
            cache = json.load(f)
        matches = sorted(cache["matches"].values(), key=lambda m: m["match_seq_num"], reverse=True)[:5000]
        with open(os.path.join(SCRATCH, "mm_library.json"), encoding="utf-8") as f:
            lib = json.load(f)
        with open(os.path.join(SCRATCH, "mm_details.json"), encoding="utf-8") as f:
            det = json.load(f)
        det.pop("_failed", None)
        data, rep = U.build(matches, lib, det, RULES)
        self.assertEqual(rep["steam"]["unknown"], {"items": [], "heroes": []})
        json.loads(U.check(data, RULES))
        with open(paths.META_STATS_JSON, encoding="utf-8") as f:
            bundled = json.load(f)
        self.assertEqual(U.diff(U.substantive(bundled), U.substantive(data)), [])


# ---------------------------------------------------------------- 工作流 YAML

def _strip_comment(s: str) -> str:
    q = None
    for i, c in enumerate(s):
        if q:
            q = None if c == q else q
        elif c in "'\"":
            q = c
        elif c == "#" and (i == 0 or s[i - 1] == " "):
            return s[:i]
    return s


def parse_yaml(text: str):
    """够用的 YAML 子集解析（块映射、块序列、| 块文本、引号字符串），检查工作流结构用；装了 PyYAML 时另外再用它解析一遍。"""
    assert "\t" not in text, "YAML 里不能有制表符"
    lines = text.split("\n")
    pos = 0

    def ind(s):
        return len(s) - len(s.lstrip(" "))

    def skip():
        nonlocal pos
        while pos < len(lines) and (not lines[pos].strip() or lines[pos].lstrip().startswith("#")):
            pos += 1

    def scalar(s):
        s = _strip_comment(s).strip()
        if s[:1] in ("'", '"'):
            assert len(s) >= 2 and s[-1] == s[0], s
            return s[1:-1]
        if s in ("true", "false"):
            return s == "true"
        return int(s) if re.fullmatch(r"-?\d+", s) else s

    def block_text(parent):
        nonlocal pos
        body = []
        while pos < len(lines) and (not lines[pos].strip() or ind(lines[pos]) > parent):
            body.append(lines[pos])
            pos += 1
        while body and not body[-1].strip():
            body.pop()
        cut = min(ind(b) for b in body if b.strip())
        return "\n".join(b[cut:] for b in body) + "\n"

    def node(i):
        skip()
        return seq(i) if lines[pos].strip().startswith("- ") else mapping(i)

    def value(rest, i):
        nonlocal pos
        rest = _strip_comment(rest).strip()
        if rest in ("|", "|-", ">"):
            return block_text(i)
        if rest:
            return scalar(rest)
        skip()
        if pos < len(lines) and (ind(lines[pos]) > i or (ind(lines[pos]) == i and lines[pos].strip().startswith("- "))):
            return node(ind(lines[pos]))
        return None

    def mapping(i):
        nonlocal pos
        d = {}
        while True:
            skip()
            if pos >= len(lines) or ind(lines[pos]) < i:
                return d
            line = lines[pos]
            assert ind(line) == i, f"第 {pos + 1} 行缩进不对：{line!r}"
            if line.strip().startswith("- "):
                return d
            body = line.strip()
            key, sep, rest = body.partition(":")
            assert sep and re.fullmatch(r"[A-Za-z0-9_-]+", key), f"第 {pos + 1} 行不是 key: value：{line!r}"
            assert rest == "" or rest.startswith(" "), line
            assert key not in d, f"重复的键 {key}"
            pos += 1
            d[key] = value(rest, i)

    def seq(i):
        nonlocal pos
        out = []
        while True:
            skip()
            if pos >= len(lines) or ind(lines[pos]) != i or not lines[pos].strip().startswith("- "):
                return out
            content = lines[pos][i + 2:]
            if re.match(r"[A-Za-z0-9_-]+:( |$)", content):
                lines[pos] = " " * (i + 2) + content
                out.append(mapping(i + 2))
            else:
                pos += 1
                out.append(scalar(content))

    doc = node(0)
    skip()
    assert pos >= len(lines), f"第 {pos + 1} 行没解析：{lines[pos]!r}"
    return doc


class WorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(WORKFLOW, encoding="utf-8") as f:
            cls.text = f.read()
        cls.wf = parse_yaml(cls.text)

    def steps(self):
        return self.wf["jobs"]["update"]["steps"]

    def step(self, needle):
        return next(s for s in self.steps() if needle in (s.get("name") or "") + (s.get("uses") or ""))

    def test_triggers_and_permissions(self):
        on = self.wf["on"]
        self.assertEqual(on["schedule"], [{"cron": "0 20 * * *"}])  # UTC 20:00 = 北京时间 04:00
        self.assertEqual(on["workflow_dispatch"]["inputs"]["matches"]["default"], "5000")
        self.assertEqual(self.wf["permissions"], {"contents": "write"})
        self.assertEqual(self.wf["jobs"]["update"]["runs-on"], "ubuntu-latest")

    def test_cache_and_script(self):
        cache = self.step("actions/cache@v4")
        self.assertEqual(cache["with"]["restore-keys"], "mm-details-")
        self.assertTrue(cache["with"]["key"].startswith("mm-details-"))
        self.assertEqual(cache["with"]["path"], ".mm-cache")
        gen = self.step("生成并校验")
        self.assertIn("tools/update_meta_stats.py", gen["run"])
        self.assertIn("--mm-cache .mm-cache/mm_details.json", gen["run"])
        self.assertIn("--fallback", gen["run"])
        self.assertEqual(gen["env"]["STEAM_API_KEY"], "${{ secrets.STEAM_API_KEY }}")
        self.assertNotIn("${{ github.event.inputs.matches", gen["run"])  # 输入只经环境变量传入，不直接拼进脚本

    def test_missing_secret_gives_chinese_error(self):
        first = self.steps()[0]
        self.assertIn("STEAM_API_KEY", first["name"])
        self.assertIn('[ -z "$STEAM_API_KEY" ]', first["run"])
        self.assertIn("::error", first["run"])
        self.assertIn("Secrets", first["run"])
        self.assertIn("exit 1", first["run"])

    def test_publishes_only_to_data_branch(self):
        pub = self.step("发布到 data 分支")["run"]
        self.assertIn("git push origin HEAD:data", pub)
        self.assertIn("switch --orphan data", pub)
        self.assertIn("--unchanged", pub)  # 没有实质变化时跳过推送
        self.assertIn("README.md", pub)
        self.assertNotRegex(self.text, r"push[^\n]*\bmain\b")
        self.assertNotIn("--force", self.text)
        # 除了 secrets.STEAM_API_KEY 不出现任何 Key
        self.assertEqual(set(re.findall(r"secrets\.(\w+)", self.text)), {"STEAM_API_KEY"})

    def test_matches_pyyaml_if_available(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("没装 PyYAML")
        doc = yaml.safe_load(self.text)
        doc["on"] = doc.pop(True)  # YAML 1.1 把 on 读成 True
        self.assertEqual(doc, self.wf)


def _pool_set(npc: str, n: int, skip: int = 0) -> list:
    """npc 商店池里 n 件能算「成品 / 古董」的装备（跳过前 skip 件），用来拼假构筑。"""
    gd = RULES["gamedata"]
    ants = {a for p in gd["pools"].values() for a in p["antiques"]}
    pool = REF["hero_pools"][npc]
    ok = [x for x in pool["antiques"] + pool["items"] if metastats.item_kind(gd, x, ants) in ("antique", "regular")]
    return ok[skip:skip + n]


class _MM:
    """拼假的 Midway of Madness 构筑列表和详情。"""

    def __init__(self):
        self.lib, self.det, self.n = {"asOf": "2026-12-15", "matches": []}, {}, 0

    def add(self, players, diff, sec, won=True, slot=0):
        """players：[(英雄短名, 装备列表, 纪念品, 强化短 id 列表), ...]，第 slot 个是发布者本人。"""
        self.n += 1
        pid = f"p{self.n:03d}"
        self.lib["matches"].append({"difficulty": diff, "endedAt": 1_797_000_000 + self.n, "publication": {"id": pid},
                                    "build": {"hero": players[slot][0], "slot": slot}})
        ps = []
        for i, (hero, items, souv, augs) in enumerate(players):
            its = [{"name": n, "slot": s, "souvenir": 0,
                    "affixes": [{"name": metastats.AFFIX + a} for a in (augs if s == 0 else augs[:1])]
                    + [{"name": metastats.AFFIX + "eldritch_max_health"}]}
                   for s, n in enumerate(items)]
            its += [{"name": n, "slot": -1, "souvenir": 1, "affixes": None} for n in souv]
            ps.append({"slot": i, "hero": hero, "items": its})
        self.det[pid] = {"difficulty": diff, "won": won, "seconds": sec, "slot": slot, "players": ps}
        return pid


class HeroBuildsTest(unittest.TestCase):
    """高难通关路线：只要胜利局、难 6+ 优先（高难在前、同难度用时短的在前）、不够补难 5、装备高度重合去重、残缺构筑过滤、
    主角不够时补队友槽位；31 位英雄都有 slug，schema 仍是 1，v1.5.1 的客户端照样能读。"""
    GYRO, LC = "npc_dota_hero_gyrocopter", "npc_dota_hero_legion_commander"

    def setUp(self):
        g = REF["hero_pools"][self.GYRO]
        self.augs = REF["tujian_augments"]["heroes"][self.GYRO]
        self.sv = g["souvenirs"][:2]
        self.X, self.Y, self.Z = _pool_set(self.GYRO, 6), _pool_set(self.GYRO, 6, 6), _pool_set(self.GYRO, 5, 12)
        self.assertEqual(len(self.Z), 5)
        self.lc = _pool_set(self.LC, 5)

    def mm(self):
        mm = _MM()
        gyro = lambda items, augs=None: ("gyrocopter", items, self.sv, augs or self.augs[:5])  # noqa: E731
        mm.add([gyro(self.X)], 7, 2600)
        self.fast = mm.add([gyro(list(reversed(self.X)))], 7, 2400)  # 和上一套装备完全相同、用时更短：留它
        mm.add([gyro(self.X[:5] + [self.Y[0]])], 6, 2000)  # 和 X 有 5 件相同：去掉
        self.y6 = mm.add([gyro(self.Y)], 6, 2300)
        self.z5 = mm.add([gyro(self.Z)], 5, 2100)
        mm.add([gyro(self.Z[:3])], 9, 1900)  # 只有 3 件成品：残缺，过滤
        mm.add([gyro(self.Y[:2] + self.Z[:4])], 12, 1800, won=False)  # 输了：不要
        # 军团指挥官只出现在别人发布的构筑里（队友槽位）：至少 4 件成品才补上
        self.ally = mm.add([gyro(self.Z[1:4]), ("legion_commander", self.lc, [], [])], 6, 2500)
        mm.add([gyro(self.X[:3]), ("legion_commander", self.lc[:3], [], [])], 8, 2200)
        return mm

    def test_order_dedupe_fallback_and_ally(self):
        mm = self.mm()
        out = U.hero_builds(mm.lib, mm.det, RULES, per_hero=3)
        g = out[self.GYRO]["builds"]
        self.assertEqual([(b["id"], b["diff"], b["sec"]) for b in g],
                         [(self.fast, 7, 2400), (self.y6, 6, 2300), (self.z5, 5, 2100)])
        self.assertEqual(out[self.GYRO]["n6"], 7)  # 难 6+ 的胜利主角构筑（含残缺的，不含输掉的）
        top = g[0]
        self.assertEqual(set(top["items"]), set(self.X))
        gd = RULES["gamedata"]
        ants = set(REF["hero_pools"][self.GYRO]["antiques"])
        kinds = [x in ants for x in top["items"]]
        self.assertEqual(kinds, sorted(kinds, reverse=True))  # 古董在前
        self.assertEqual(top["souvenirs"], self.sv)
        self.assertTrue(all(not x.startswith(U.SOUVENIR_PREFIX) for x in top["items"]))
        self.assertEqual(top["augments"][0], self.augs[0])  # 镶嵌次数最多的在前，最多 4 个，邪异词缀不算
        self.assertLessEqual(len(top["augments"]), U.BUILD_AUGS)
        self.assertTrue(all(not a.startswith("eldritch_") for b in g for a in b["augments"]))
        self.assertNotIn("ally", top)
        lc = out[self.LC]
        self.assertEqual(lc["n6"], 0)
        self.assertEqual([(b["id"], b.get("ally")) for b in lc["builds"]], [(self.ally, 1)])
        self.assertTrue(all(metastats._build_ok(b) for h in out.values() for b in h["builds"]))
        self.assertTrue(gd)

    def test_six_plus_first_then_five(self):
        mm = self.mm()
        two = U.hero_builds(mm.lib, mm.det, RULES, per_hero=2)[self.GYRO]["builds"]
        self.assertEqual([b["diff"] for b in two], [7, 6])  # 难 6+ 够了就不补难 5
        five = U.hero_builds(mm.lib, mm.det, RULES)[self.GYRO]["builds"]
        self.assertEqual([b["diff"] for b in five], [7, 6, 5])  # 不够 5 套：补难 5

    def test_attach_slugs_and_v151_compat(self):
        mm = self.mm()
        data, rep = U.build(synth_matches(520), mm.lib, mm.det, RULES)
        text = U.check(data, RULES)
        back = json.loads(text)
        self.assertEqual(back["schema"], 1)
        self.assertEqual(back["fields"], metastats.FIELDS)
        self.assertEqual(set(back), {"schema", "meta", "fields", "heroes", "global"})
        self.assertEqual(len(back["heroes"]), 31)
        for npc, h in back["heroes"].items():
            self.assertEqual(h["slug"], REF["hero_pools"][npc]["id"])
            self.assertIn(f"hero={h['slug']}&", metastats.builds_url(h["slug"]))
        self.assertEqual(metastats.builds_url(back["heroes"][self.LC]["slug"]),
                         "https://midwaymadness.org/zh/builds?hero=legion_commander&difficulty=6plus")
        self.assertEqual(rep["routes"]["builds"], sum(len(h["builds"]) for h in back["heroes"].values()))
        self.assertEqual(len(back["heroes"][self.GYRO]["builds"]), 3)
        _v151().validate(back)

    def test_fallback_keeps_old_builds(self):
        mm = self.mm()
        old, _ = U.build(synth_matches(520), mm.lib, mm.det, RULES)
        data, rep = U.build(synth_matches(600, seq0=5000), None, {}, RULES, fallback=old)
        self.assertTrue(rep["community"]["fallback"])
        self.assertEqual(data["heroes"][self.GYRO]["builds"], old["heroes"][self.GYRO]["builds"])
        self.assertEqual(data["heroes"][self.GYRO]["n6"], old["heroes"][self.GYRO]["n6"])
        self.assertTrue(all(h["slug"] for h in data["heroes"].values()))
        U.check(data, RULES)

    def test_validate_rejects_bad_builds(self):
        mm = self.mm()
        data, _ = U.build(synth_matches(520), mm.lib, mm.det, RULES)
        for bad in ({"id": "x", "diff": "7", "sec": 1, "items": []}, {"id": "x", "diff": 7, "sec": 1, "items": ["x"] * 7},
                    {"id": "x", "diff": 7, "sec": 1, "items": ["<script>"]}):
            d = json.loads(json.dumps(data))
            d["heroes"][self.GYRO]["builds"] = [bad]
            with self.assertRaisesRegex(ValueError, "builds"):
                metastats.validate(d)
        d = json.loads(json.dumps(data))
        d["heroes"][self.GYRO]["slug"] = "../x"
        with self.assertRaisesRegex(ValueError, "slug"):
            metastats.validate(d)

    def test_bundled_has_routes_for_all_31(self):
        with open(paths.META_STATS_JSON, encoding="utf-8") as f:
            data = json.load(f)
        metastats.validate(data)
        _v151().validate(data)
        self.assertLess(len(json.dumps(data, ensure_ascii=False).encode("utf-8")), 260 * 1024)
        self.assertEqual({h["slug"] for h in data["heroes"].values()}, {p["id"] for p in REF["hero_pools"].values()})
        for npc, h in data["heroes"].items():
            self.assertTrue(1 <= len(h["builds"]) <= 5, npc)
            diffs = [b["diff"] for b in h["builds"]]
            self.assertEqual(diffs, sorted(diffs, reverse=True), npc)
            self.assertTrue(all(len(b["items"]) >= U.BUILD_MIN_ITEMS for b in h["builds"]), npc)
            for i, a in enumerate(h["builds"]):
                for b in h["builds"][i + 1:]:
                    self.assertFalse(U._overlaps(a["items"], b["items"]), npc)


def _v151():
    """v1.5.1 发布时的 midway/metastats.py（从 git 标签里取）：用来确认新数据旧客户端照样能读。没有 git 历史时跳过。"""
    import subprocess
    import types
    try:
        src = subprocess.run(["git", "show", "v1.5.1:midway/metastats.py"], cwd=ROOT, capture_output=True,
                             check=True, timeout=30).stdout.decode("utf-8")
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as e:
        raise unittest.SkipTest(f"拿不到 v1.5.1 的 metastats.py：{e}")
    mod = types.ModuleType("midway._metastats_v151")
    mod.__package__ = "midway"
    exec(compile(src, "metastats_v151.py", "exec"), mod.__dict__)
    return mod


if __name__ == "__main__":
    unittest.main()
