import io
import os
import re
import tempfile
import threading
import unittest

from midway import __version__, gsi, runlog


class TeeTest(unittest.TestCase):
    def make(self, home="C:\\Users\\someone"):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        f, path = runlog.open_log(self.tmp.name)
        self.addCleanup(f.close)
        console = io.StringIO()
        lock, state = threading.Lock(), {"bol": True}
        return runlog.Tee(console, f, lock, state, home=home), runlog.Tee(io.StringIO(), f, lock, state, home=home), \
            console, path

    def read(self, path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_console_unchanged_and_file_has_times(self):
        out, err, console, path = self.make()
        out.write("第一行\n第二")
        err.write("行接着写\n")
        out.write("C:\\Users\\someone\\x.txt\n")
        self.assertEqual(console.getvalue(), "第一行\n第二C:\\Users\\someone\\x.txt\n")
        lines = self.read(path).splitlines()
        self.assertEqual(len(lines), 3)
        for line in lines:
            self.assertRegex(line, r"^\d\d:\d\d:\d\d ")
        self.assertTrue(lines[0].endswith("第一行"))
        self.assertTrue(lines[1].endswith("第二行接着写"))  # stdout、stderr 共用行首状态，不会多插时间
        self.assertTrue(lines[2].endswith("%USERPROFILE%\\x.txt"))  # 用户目录不写进文件

    def test_broken_console_does_not_stop_logging(self):
        class Broken(io.StringIO):
            def write(self, s):
                raise OSError("console closed")

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        f, path = runlog.open_log(tmp.name)
        tee = runlog.Tee(Broken(), f, threading.Lock(), {"bol": True}, home="")
        self.assertEqual(tee.write("还在写\n"), len("还在写\n"))
        f.close()
        self.assertIn("还在写", self.read(path))

    def test_rotation(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, runlog.NAME)
            with open(path, "w", encoding="utf-8") as f:
                f.write("x" * (runlog.MAX_BYTES + 10))
            f, p = runlog.open_log(d)
            f.write("新的\n")
            f.close()
            self.assertEqual(p, path)
            self.assertEqual(os.path.getsize(path + ".old"), runlog.MAX_BYTES + 10)
            self.assertEqual(self.read(path), "新的\n")

    def test_unwritable_dir(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = os.path.join(d, "logs")
            open(blocker, "w").close()  # 同名文件挡住，建不了目录
            f, _ = runlog.open_log(blocker)
            self.assertIsNone(f)

    def test_header(self):
        h = runlog.header()
        self.assertIn(f"v{__version__}", h)
        self.assertIn("源码运行", h)
        self.assertTrue(re.match(r"^===== \d{4}-\d\d-\d\d ", h))


class AccountLabelTest(unittest.TestCase):
    def test_only_last_four_digits(self):
        self.assertEqual(gsi.account_label("123456789"), "…6789")
        self.assertEqual(gsi.account_label("42"), "42")
        self.assertEqual(gsi.account_label(""), "")


if __name__ == "__main__":
    unittest.main()
