"""完整的 KV3 v5 解析：手工构造的数据块 + 本机游戏文件（没装游戏时跳过）。"""
import os
import struct
import unittest

from midway import kv3, paths
from tests.test_kv3_achievements import lz4_literals, make_resource


def _align(b: bytearray, n: int):
    b.extend(b"\0" * ((-len(b)) % n))


def make_blob(compress: bool = True, extra_int: bool = False) -> bytes:
    """{"a": "x", "n": 5, "f": 1.5, "arr": ["s1", "s2"], "aux": [7, 8], "t": True, "o": {"k": -1 → ""}}"""
    table = ["a", "x", "n", "arr", "s1", "s2", "f", "aux", "t", "o", "k"]
    body = b"".join(s.encode() + b"\0" for s in table)
    b1 = bytearray(body)
    _align(b1, 4)
    b1 += struct.pack("<III", len(table), 7, 8)  # 字符串个数 + 辅助区的两个整数（aux 数组的值）
    counts = [7, 1]  # 根对象 7 个成员，o 里 1 个
    bytes2 = bytes([2, 2])  # arr、aux 的长度（类型 24/25 的长度放在字节区）
    ints2 = [0, 1, 2, 5, 6, 3, 4, 5, 7, 8, 9, 10, -1] + ([99] if extra_int else [])
    eights2 = [1.5]
    types = bytes([9, 6, 11, 5, 24, 6, 25, 11, 13, 9, 6])
    b2 = bytearray(struct.pack(f"<{len(counts)}I", *counts))
    b2 += bytes2
    _align(b2, 4)
    b2 += struct.pack(f"<{len(ints2)}i", *ints2)
    _align(b2, 8)
    b2 += struct.pack(f"<{len(eights2)}d", *eights2)
    b2 += types + struct.pack("<I", 0xFFEEDD00)
    p1, p2 = (lz4_literals(bytes(b1)), lz4_literals(bytes(b2))) if compress else (bytes(b1), bytes(b2))
    h = bytearray(120)
    struct.pack_into("<I", h, 0, kv3.KV3_V5)
    struct.pack_into("<I", h, 20, 1 if compress else 0)
    struct.pack_into("<III", h, 28, len(body), 3, 0)  # 字符串区字节数、缓冲区1 整数个数、8 字节个数
    struct.pack_into("<I", h, 40, len(types))
    struct.pack_into("<II", h, 48, len(b1) + len(b2), len(p1) + len(p2) if compress else 0)
    struct.pack_into("<IIII", h, 72, len(b1), len(p1) if compress else 0, len(b2), len(p2) if compress else 0)
    struct.pack_into("<IIII", h, 88, len(bytes2), 0, len(ints2), len(eights2))
    struct.pack_into("<I", h, 108, len(counts))
    return bytes(h) + p1 + p2


EXPECTED = {"a": "x", "n": 5, "f": 1.5, "arr": ["s1", "s2"], "aux": [7, 8], "t": True, "o": {"k": ""}}


class KV3ParseTest(unittest.TestCase):
    def test_parse_lz4_and_uncompressed(self):
        self.assertEqual(kv3.parse(make_blob()), EXPECTED)
        self.assertEqual(kv3.parse(make_blob(compress=False)), EXPECTED)
        self.assertEqual(kv3.resource_parse(make_resource(make_blob())), EXPECTED)

    def test_leftover_data_is_an_error(self):
        # 多出一个没用到的整数：说明格式理解有偏差，要报错而不是给出错的数据
        with self.assertRaises(kv3.KV3Error):
            kv3.parse(make_blob(extra_int=True))

    def test_truncated(self):
        blob = make_blob(compress=False)
        with self.assertRaises(kv3.KV3Error):
            kv3.parse(blob[:-6])

    def test_strings_still_work(self):
        self.assertEqual(kv3.strings(make_blob())[:3], ["a", "x", "n"])


VPK = os.path.join(paths.dota_dir() or "", "game", "dota", "pak01_dir.vpk")


@unittest.skipUnless(os.path.isfile(VPK), "需要本机安装 Dota 2")
class RealVdataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from midway.vpk import VPK as Reader
        cls.vpk = Reader(VPK)

    def test_all_vdata_files_parse(self):
        failed = []
        for p in self.vpk.find(".vdata_c"):
            raw = self.vpk.read(p)
            data = kv3.resource_blocks(raw).get("DATA")
            if data is None or data[:4] != b"\x053VK":
                continue
            try:
                kv3.parse(data)
            except kv3.KV3Error as e:
                failed.append((p, str(e)))
        self.assertEqual(failed, [])

    def test_item_pool_and_shop_rules(self):
        pool = kv3.resource_parse(self.vpk.read("scripts/dark_carnival_game_mode_item_pool.vdata_c"))
        heroes = {k: v for k, v in pool.items() if isinstance(v, dict)}
        self.assertGreaterEqual(len(heroes), 20)
        lc = heroes["legion_commander"]
        self.assertEqual(lc["m_sHeroName"], "npc_dota_hero_legion_commander")
        self.assertIn("item_dc_minotaur_horn", lc["m_Antiques"]["m_vecItemNames"])
        mode = kv3.resource_parse(self.vpk.read("scripts/dark_carnival_game_mode.vdata_c"))
        act = next(v for v in mode.values() if isinstance(v, dict) and "m_nShopMaxItems" in v)
        self.assertIsInstance(act["m_nShopMaxItems"], int)
        self.assertIsInstance(act["m_flShopUpgradeItemWeightMultiplier"], float)
        self.assertTrue(act["m_LimitedTimeOfferItems"]["m_vecItemNames"])


if __name__ == "__main__":
    unittest.main()
