import os
import struct
import tempfile
import unittest
import zlib

from midway import itemstats, vtex
from midway.icons import IconStore
from midway.itemstats import VAL_CLOSE, VAL_OPEN

VARS = {"mana": "魔法值", "move_speed": "移动速度", "str": "力量", "all": "全属性", "selected_attrib": "所选属性",
        "armor": "护甲", "evasion": "闪避"}


class ItemStatsTest(unittest.TestCase):
    def test_lines_rules(self):
        body = {"AbilityValues": {"bonus_mana": "300", "move": "15", "zero": "0", "levels": "10 20 30",
                                  "neg": "-10", "aura": {"value": "150", "affected_by_aoe_increase": "1"}},
                "ItemBaseLevel": "2"}
        loc = {"dota_tooltip_ability_item_x_bonus_mana": "+$mana",
               "dota_tooltip_ability_item_x_move": "%+$move_speed",
               "dota_tooltip_ability_item_x_zero": "+$str",
               "dota_tooltip_ability_item_x_levels": "+$str",
               "dota_tooltip_ability_item_x_neg": "+$armor",
               "dota_tooltip_ability_item_x_aura": "光环的施法距离加成：<font color='#fff'></font>"}
        st = itemstats.build("item_x", body, loc, VARS)
        self.assertEqual(st["lines"], [
            {"sign": "+", "value": "300", "label": "魔法值"},
            {"sign": "+", "value": "15%", "label": "移动速度"},
            {"sign": "+", "value": "20", "label": "力量"},       # 按 ItemBaseLevel 取第 2 级
            {"sign": "", "value": "-10", "label": "护甲"},        # 数值自带负号
            {"sign": "", "value": "150", "label": "光环的施法距离加成"},  # 去掉结尾冒号
        ])

    def test_selected_attribute_relabel(self):
        body = {"AbilityValues": {"bonus_primary_stat": "15", "bonus_secondary_stat": "10"}}
        loc = {"dota_tooltip_ability_item_v_bonus_primary_stat": "+$selected_attrib",
               "dota_tooltip_ability_item_v_bonus_secondary_stat": "+$all"}
        labels = [line["label"] for line in itemstats.build("item_v", body, loc, VARS)["lines"]]
        self.assertEqual(labels, ["所选属性", "其他两种属性"])

    def test_description_cooldown_notes(self):
        body = {"AbilityValues": {"movement_speed": "900", "mult": "25", "stun": "1.50"},
                "AbilityCooldown": "16.0", "AbilityManaCost": "0"}
        loc = {"dota_tooltip_ability_item_h_description":
               "<h1>主动：奔袭冲撞</h1>以%movement_speed%的速度冲刺，<font color='#2dd5e4'>眩晕</font>%stun%秒，"
               "伤害为%mult%%%移动速度，%unknown%。<br><br><h1>被动：坚韧</h1>50%%几率",
               "dota_tooltip_ability_item_h_note0": "不能与%mult%件叠加。"}
        st = itemstats.build("item_h", body, loc, VARS)
        self.assertEqual([a["title"] for a in st["abilities"]], ["主动：奔袭冲撞", "被动：坚韧"])
        text = st["abilities"][0]["text"]
        self.assertIn(f"以{VAL_OPEN}900{VAL_CLOSE}的速度", text)
        self.assertIn(f"眩晕{VAL_OPEN}1.5{VAL_CLOSE}秒", text)
        self.assertIn(f"{VAL_OPEN}25{VAL_CLOSE}%移动速度", text)
        self.assertIn("?", text)  # 找不到的数值键
        self.assertEqual(st["abilities"][1]["text"], "50%几率")
        self.assertEqual(st["cooldown"], "16")
        self.assertNotIn("manacost", st)  # 为 0 不显示
        self.assertEqual(st["notes"], [f"不能与{VAL_OPEN}25{VAL_CLOSE}件叠加。"])

    def test_fallback_templates_when_no_tooltips(self):
        body = {"AbilityValues": {"bonus_armor": "4.00000", "bonus_evasion": "16", "secret": "3"}}
        st = itemstats.build("item_pelt", body, {}, VARS)
        self.assertEqual(st["lines"], [{"sign": "+", "value": "4", "label": "护甲"},
                                       {"sign": "+", "value": "16%", "label": "闪避"}])

    def test_nothing_to_show(self):
        self.assertIsNone(itemstats.build("item_empty", {"AbilityValues": {"x": "1"}}, {"other": "a"}, VARS))


def make_vtex(width: int, height: int, fmt: int, pixels: bytes, red2: bytes = b"") -> bytes:
    data = bytearray(40)
    struct.pack_into("<HH", data, 0, 1, 0)
    struct.pack_into("<HHHBB", data, 20, width, height, 1, fmt, 1)
    struct.pack_into("<II", data, 32, 8, 0)
    blocks = [(b"RED2", red2), (b"DATA", bytes(data))] if red2 else [(b"DATA", bytes(data))]
    head = struct.pack("<IHHII", 0, 12, 0, 8, len(blocks))
    table, body = b"", b""
    base = 16 + 12 * len(blocks)
    for i, (kind, blob) in enumerate(blocks):
        field_pos = 16 + 12 * i + 4
        table += kind + struct.pack("<II", base + len(body) - field_pos, len(blob))
        body += blob
    return head + table + body + pixels


def dxt5_block(alpha: int, color565: int) -> bytes:
    # 两个端点相同、所有索引为 0：整个 4×4 块是同一个颜色和透明度
    return bytes([alpha, alpha]) + b"\0" * 6 + struct.pack("<HHI", color565, color565, 0)


class VTexTest(unittest.TestCase):
    def test_dxt5_solid_block(self):
        raw = make_vtex(4, 4, vtex.FMT_DXT5, dxt5_block(255, 0xF800))
        w, h, rgba = vtex.decode(raw)
        self.assertEqual((w, h), (4, 4))
        self.assertEqual(rgba[:4], bytes([255, 0, 0, 255]))
        self.assertEqual(len(set(rgba[i:i + 4] for i in range(0, len(rgba), 4))), 1)

    def test_ycocg_conversion(self):
        out = vtex._ycocg_to_rgba(bytes([128, 128, 0, 200, 138, 128, 0, 100]))
        self.assertEqual(out, bytes([200, 200, 200, 255, 110, 100, 90, 255]))
        raw = make_vtex(4, 4, vtex.FMT_DXT5, dxt5_block(100, 0x8400), red2=b"Texture Compiler Version Image YCoCg Conversion")
        _, _, rgba = vtex.decode(raw)
        self.assertEqual(rgba[3], 255)  # YCoCg 贴图没有透明通道

    def test_bgra_and_png(self):
        raw = make_vtex(2, 1, vtex.FMT_BGRA8888, bytes([1, 2, 3, 4, 5, 6, 7, 8]))
        w, h, rgba = vtex.decode(raw)
        self.assertEqual((w, h, rgba), (2, 1, bytes([3, 2, 1, 4, 7, 6, 5, 8])))
        png = vtex.to_png(w, h, rgba)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        idat = png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8]
        self.assertEqual(zlib.decompress(idat), b"\0" + rgba)

    def test_resize_keeps_uniform_color(self):
        w, h, rgba = vtex.resize(4, 4, bytes([10, 20, 30, 255]) * 16, 2)
        self.assertEqual((w, h), (2, 2))
        self.assertEqual(rgba, bytes([10, 20, 30, 255]) * 4)

    def test_truncated(self):
        with self.assertRaises(vtex.VTexError):
            vtex.decode(make_vtex(4, 4, vtex.FMT_DXT5, b"\0" * 8))


class IconStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dota = os.path.join(self.tmp.name, "dota 2 beta")
        img_dir = os.path.join(self.dota, "game", "dota_addons", "dark_carnival", "panorama", "images", "items")
        os.makedirs(img_dir)
        with open(os.path.join(img_dir, "x_png.vtex_c"), "wb") as f:
            f.write(make_vtex(4, 4, vtex.FMT_DXT5, dxt5_block(255, 0x07E0)))
        self.items = {"item_x": {"icon": "addon:panorama/images/items/x_png.vtex_c"},
                      "item_evil": {"icon": "addon:../../../evil"}, "item_none": {}}
        self.store = IconStore(self.dota, self.items, "7029", root=os.path.join(self.tmp.name, "icons"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_decode_cache_and_resize(self):
        png = self.store.png("item_x")
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, "icons", "7029", "item_x.png")))
        self.assertEqual(self.store.png("item_x"), png)  # 第二次走缓存
        small = self.store.png("item_x", 2)
        self.assertEqual(struct.unpack(">II", small[16:24]), (2, 2))

    def test_rejects_bad_names_and_paths(self):
        self.assertIsNone(self.store.png("../item_x"))
        self.assertIsNone(self.store.png("item_none"))
        self.assertIsNone(self.store.png("item_evil"))
        self.assertIsNone(self.store.png("item_unknown"))


if __name__ == "__main__":
    unittest.main()
