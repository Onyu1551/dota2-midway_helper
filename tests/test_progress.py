import json
import os
import tempfile
import unittest

from midway import achievements as ach
from midway.progress import Progress

DEFS = {
    "list": [
        {"id": "play_the_mode", "cn": "游玩 迷乱奇境", "note": "", "secret": False, "target": None},
        {"id": ach.ANTIQUE_ONE, "cn": "打造一件古董", "note": "", "secret": False, "target": None},
        {"id": ach.ANTIQUE_ALL, "cn": "打造2件不同的古董", "note": "", "secret": False, "target": 2},
        {"id": "secret_one", "cn": "隐藏的", "note": "", "secret": True, "target": None},
        {"id": ach.ALL, "cn": "完成所有成就", "note": "", "secret": False, "target": None},
    ],
    "antiques": ["item_dc_a", "item_dc_b", "item_dc_c"],
}
ITEMS = {
    "item_dc_a": {"cn": "甲古董", "kind": "antique", "custom": True},
    "item_dc_b": {"cn": "乙古董", "kind": "antique", "custom": True},
    "item_dc_c": {"cn": "丙古董", "kind": "antique", "custom": True},
    "item_dc_mid": {"cn": "中间古董", "kind": "antique", "custom": True},  # 不计入成就的中间件
    "item_sange": {"cn": "散华", "kind": "item", "custom": False},
}


def payload(account=None):
    return {"player": {"accountid": account} if account else {}}


class ProgressTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "progress.json")
        self.logs = []

    def tearDown(self):
        self.tmp.cleanup()

    def make(self):
        return Progress(self.path, DEFS, ITEMS, log=self.logs.append)

    def row(self, s, aid):
        return next(r for r in s["achievements"] if r["id"] == aid)

    def test_auto_record_only_counted_antiques(self):
        p = self.make()
        new = p.observe(payload("111"), ["item_sange", "item_dc_mid", "item_dc_a", "item_dc_a"])
        self.assertEqual(new, ["item_dc_a"])
        self.assertEqual(p.observe(payload("111"), ["item_dc_a"]), [])  # 已记过的不重复记
        s = p.summary()
        self.assertEqual(s["account"], "111")
        self.assertEqual((s["antiques"]["count"], s["antiques"]["target"]), (1, 2))
        self.assertEqual(s["antiques"]["items"][0], {"name": "item_dc_a", "cn": "甲古董", "crafted": True, "how": "auto"})
        self.assertTrue(self.row(s, ach.ANTIQUE_ONE)["done"])
        self.assertTrue(self.row(s, ach.ANTIQUE_ONE)["auto"])
        self.assertFalse(self.row(s, ach.ANTIQUE_ALL)["done"])
        self.assertEqual(p.pending_antiques(), {"item_dc_b", "item_dc_c"})
        self.assertTrue(any("甲古董" in m for m in self.logs))

    def test_target_reached_clears_pending(self):
        p = self.make()
        p.observe(payload("111"), ["item_dc_a"])
        p.set_antique("item_dc_c", True)
        s = p.summary()
        self.assertTrue(s["antiques"]["complete"])
        self.assertTrue(self.row(s, ach.ANTIQUE_ALL)["auto"])
        self.assertEqual(p.pending_antiques(), set())
        self.assertEqual(s["antiques"]["items"][2]["how"], "manual")

    def test_manual_ticks_and_all_achievements(self):
        p = self.make()
        self.assertTrue(p.set_done("play_the_mode", True))
        self.assertFalse(p.set_done("no_such", True))
        self.assertFalse(p.set_antique("item_sange", True))  # 不在计入清单里
        p.set_antique("item_dc_a", True)
        p.set_antique("item_dc_b", True)
        p.set_done("secret_one", True)
        s = p.summary()
        self.assertTrue(self.row(s, ach.ALL)["done"])
        self.assertTrue(self.row(s, ach.ALL)["auto"])
        self.assertEqual(s["done_count"], 5)
        p.set_done("secret_one", False)
        self.assertFalse(self.row(p.summary(), ach.ALL)["done"])

    def test_persistence_and_account_migration(self):
        p = self.make()
        p.set_done("play_the_mode", True)         # 还没收到账号：记在 default 下
        p.observe(payload("222"), ["item_dc_b"])  # 第一次认出账号：default 的记录归到这个账号
        q = self.make()                           # 重新读文件
        s = q.summary()
        self.assertEqual(s["account"], "222")
        self.assertTrue(self.row(s, "play_the_mode")["done"])
        self.assertEqual(s["antiques"]["count"], 1)
        q.observe(payload("333"), [])             # 换账号：另起一份
        s3 = q.summary()
        self.assertEqual((s3["account"], s3["antiques"]["count"], s3["done_count"]), ("333", 0, 0))
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(set(json.load(f)["profiles"]), {"222", "333"})

    def test_broken_file_is_ignored(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{坏了")
        self.assertEqual(self.make().summary()["done_count"], 0)

    def test_fallback_without_antique_list(self):
        p = Progress(self.path, {"list": DEFS["list"], "antiques": []}, ITEMS, log=self.logs.append)
        s = p.summary()["antiques"]
        self.assertFalse(s["list_known"])
        self.assertEqual(s["total"], 4)  # 退回到活动自定义的全部古董


if __name__ == "__main__":
    unittest.main()
