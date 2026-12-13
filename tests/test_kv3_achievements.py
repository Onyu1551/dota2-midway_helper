import struct
import unittest

from midway import achievements, kv3


def lz4_literals(data: bytes) -> bytes:
    """只含字面量的合法 LZ4 块（测试用的最简单「压缩」）。"""
    n = len(data)
    if n < 15:
        return bytes([n << 4]) + data
    rest, ext = n - 15, bytearray()
    while rest >= 255:
        ext.append(255)
        rest -= 255
    ext.append(rest)
    return bytes([0xF0]) + bytes(ext) + data


def make_kv3_v5(strings: list[str]) -> bytes:
    body = b"".join(s.encode() + b"\0" for s in strings)
    pad = (-len(body)) % 4
    buf1 = body + b"\0" * pad + struct.pack("<I", len(strings))
    packed = lz4_literals(buf1)
    header = bytearray(120)
    struct.pack_into("<I", header, 0, kv3.KV3_V5)
    struct.pack_into("<I", header, 20, 1)            # LZ4
    struct.pack_into("<I", header, 28, len(body))    # 字符串区字节数
    struct.pack_into("<IIII", header, 72, len(buf1), len(packed), 0, 0)
    return bytes(header) + packed


def make_resource(data_block: bytes) -> bytes:
    # 头：文件大小、头版本、版本、块表偏移(8)、块数(1)；块表：类型、偏移（相对偏移字段本身）、大小
    head = struct.pack("<IHHII", 0, 12, 0, 8, 1)
    table = b"DATA" + struct.pack("<II", 8, len(data_block))
    return head + table + data_block


class LZ4Test(unittest.TestCase):
    def test_literals_and_long_length(self):
        data = bytes(range(256)) * 2
        self.assertEqual(kv3.lz4_block_decompress(lz4_literals(data), len(data)), data)

    def test_overlapping_match(self):
        block = bytes([0x35]) + b"abc" + b"\x03\x00"  # 3 个字面量 + 从 3 字节前复制 9 字节
        self.assertEqual(kv3.lz4_block_decompress(block, 12), b"abcabcabcabc")

    def test_corrupt(self):
        with self.assertRaises(kv3.KV3Error):
            kv3.lz4_block_decompress(bytes([0x10]) + b"a" + b"\x09\x00", 10)
        with self.assertRaises(kv3.KV3Error):
            kv3.lz4_block_decompress(lz4_literals(b"abc"), 5)


class KV3StringsTest(unittest.TestCase):
    def test_strings_roundtrip(self):
        strs = ["generic_data_type", "#DOTA_DarkCarnivalAchievement_a", "item_x", "中文"]
        raw = make_resource(make_kv3_v5(strs))
        self.assertEqual(kv3.resource_strings(raw), strs)

    def test_rejects_unknown_version(self):
        data = bytearray(make_kv3_v5(["a"]))
        struct.pack_into("<I", data, 0, 0x4B563303)
        with self.assertRaises(kv3.KV3Error):
            kv3.strings(bytes(data))

    def test_rejects_count_mismatch(self):
        data = bytearray(make_kv3_v5(["abc", "def"]))
        struct.pack_into("<I", data, 28, 4)  # 字符串区长度改错
        with self.assertRaises(kv3.KV3Error):
            kv3.strings(bytes(data))


class FakeVPK:
    def __init__(self, files):
        self.files = files

    def read(self, path):
        return self.files[path]


class AchievementDefsTest(unittest.TestCase):
    LOC = {
        "dota_darkcarnivalachievement_first": "在<panel paneltype='Badge' level='1'><b><font color='#FFF'>小丑</font></b>难度下获胜",
        "dota_darkcarnivalachievement_collect": "打造22件不同的古董",
        "dota_darkcarnivalachievement_hidden": "抵达巅峰法师",
        "dota_darkcarnivalachievement_hidden_secret": "<panel paneltype='DOTADarkCarnivalRuneText' runecount='18'>",
        "dota_darkcarnivalachievement_note": "收集所有纪念品<br><span class='Note'>（需击败第一个首领才会计入）</span>",
    }

    def test_render_and_number(self):
        self.assertEqual(achievements.render(self.LOC["dota_darkcarnivalachievement_first"])[0], "在小丑难度下获胜")
        self.assertEqual(achievements.render(self.LOC["dota_darkcarnivalachievement_note"]),
                         ("收集所有纪念品", "（需击败第一个首领才会计入）"))
        self.assertEqual(achievements.number("击杀10 000个敌人"), 10000)
        self.assertEqual(achievements.number("获得1,000,000金钱"), 1000000)
        self.assertIsNone(achievements.number("打造一件古董"))

    def test_build_from_vdata(self):
        strs = ["generic_data_type", "collect", "#DOTA_DarkCarnivalAchievement_collect", "item_a", "item_b", "item_c",
                "first", "#DOTA_DarkCarnivalAchievement_first", "hidden", "#DOTA_DarkCarnivalAchievement_hidden",
                "#DOTA_DarkCarnivalAchievement_hidden_secret"]
        vpk = FakeVPK({achievements.VDATA: make_resource(make_kv3_v5(strs))})
        items = {"item_a": {"kind": "antique"}, "item_b": {"kind": "item"}, "item_c": {"kind": "antique"}}
        d = achievements.build(vpk, self.LOC, {}, items, log=lambda m: None)
        self.assertEqual(d["source"], "vdata")
        self.assertEqual([a["id"] for a in d["list"]], ["collect", "first", "hidden"])  # 按定义文件的顺序
        self.assertEqual(d["antiques"], ["item_a", "item_c"])
        by_id = {a["id"]: a for a in d["list"]}
        self.assertEqual(by_id["collect"]["target"], 22)
        self.assertTrue(by_id["hidden"]["secret"])
        self.assertFalse(by_id["first"]["secret"])

    def test_fallback_to_localization(self):
        logs = []
        d = achievements.build(FakeVPK({}), self.LOC, {}, {}, log=logs.append)
        self.assertEqual(d["source"], "localization")
        self.assertEqual(d["antiques"], [])
        self.assertEqual({a["id"] for a in d["list"]}, {"first", "collect", "hidden", "note"})
        self.assertTrue(logs)


if __name__ == "__main__":
    unittest.main()
