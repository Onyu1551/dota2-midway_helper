import unittest

from midway import kv


class KVTest(unittest.TestCase):
    def test_nested_comments_conditionals(self):
        text = '\ufeff// 顶部注释\n"Root"\n{\n  "a" "1" // 行尾注释\n  "b"  "x y" [$WIN32]\n' \
               '  "sub" { "k" "v" "url" "http://x//y" }\n  bare value\n}\n'
        d = kv.loads(text)
        self.assertEqual(d["Root"]["a"], "1")
        self.assertEqual(d["Root"]["b"], "x y")
        self.assertEqual(d["Root"]["sub"], {"k": "v", "url": "http://x//y"})
        self.assertEqual(d["Root"]["bare"], "value")

    def test_escapes_duplicates_base(self):
        text = '#base "other.txt"\n"lang" { "Tokens" { "K1" "say \\"hi\\"\\nnext" "k2" "old" "k2" "new" } }'
        d = kv.loads(text)
        toks = kv.tokens_section(d)
        self.assertEqual(toks["k1"], 'say "hi"\nnext')
        self.assertEqual(toks["k2"], "new")
        self.assertNotIn("#base", d)

    def test_same_block_twice_is_merged(self):
        d = kv.loads('"R" { "x" { "a" "1" } "x" { "b" "2" } }')
        self.assertEqual(d["R"]["x"], {"a": "1", "b": "2"})

    def test_utf16_decode(self):
        raw = '"R" { "名" "值" }'.encode("utf-16")
        self.assertEqual(kv.loads(kv.decode_bytes(raw))["R"]["名"], "值")


if __name__ == "__main__":
    unittest.main()
