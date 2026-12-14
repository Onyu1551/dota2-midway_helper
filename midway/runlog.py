"""运行日志 logs/helper.log：启动信息、连接诊断、报错同时写进这个文件，每行前面加上时间。
出问题时把它发给作者就能看到发生了什么。平时没有命令行窗口（免安装版和 启动助手.bat 都是无黑框运行），
这时所有输出只写进这个文件。

文件超过 1 MB 时，启动时改名成 helper.log.old，只保留上一份。不写令牌，用户目录写成 %USERPROFILE%，
Steam 账号只显示后 4 位（gsi.account_label）；写不了文件时程序照常运行。
"""
from __future__ import annotations

import os
import platform
import sys
import threading
import time

from . import __version__, paths

NAME = "helper.log"
MAX_BYTES = 1024 * 1024


class Tee:
    """写到原来的输出（命令行窗口），同时写进日志文件；日志里每行开头加时间。stdout 和 stderr 共用一个锁和行首状态。"""

    def __init__(self, stream, file, lock: threading.Lock, state: dict, home: str | None = None):
        self._stream, self._file, self._lock, self._state = stream, file, lock, state
        # 日志可能被发给别人：用户目录（含电脑用户名）在文件里写成 %USERPROFILE%
        home = home if home is not None else os.path.expanduser("~")
        self._home = home if len(home) > 3 else ""

    def write(self, text: str) -> int:
        if self._stream is not None:
            try:
                self._stream.write(text)
            except (OSError, ValueError):  # 命令行窗口已经关掉之类：不影响程序，也不影响写日志
                pass
        with self._lock:
            try:
                parts = []
                masked = text.replace(self._home, "%USERPROFILE%") if self._home else text
                for line in masked.splitlines(keepends=True):
                    if self._state["bol"]:
                        parts.append(time.strftime("%H:%M:%S "))
                    parts.append(line)
                    self._state["bol"] = line.endswith(("\n", "\r"))
                self._file.write("".join(parts))
                self._file.flush()
            except (OSError, ValueError):
                pass
        return len(text)

    def flush(self) -> None:
        if self._stream is not None:
            try:
                self._stream.flush()
            except (OSError, ValueError):
                pass

    # 没有命令行窗口时（pythonw、无控制台的免安装版）原来的输出是 None：下面几个常用属性给出安全的值
    @property
    def encoding(self) -> str:
        return getattr(self._stream, "encoding", None) or "utf-8"

    @property
    def errors(self) -> str:
        return getattr(self._stream, "errors", None) or "replace"

    def isatty(self) -> bool:
        try:
            return bool(self._stream is not None and self._stream.isatty())
        except (OSError, ValueError, AttributeError):
            return False

    def writable(self) -> bool:
        return True

    def __getattr__(self, name):  # 其他属性交给原来的输出
        if self._stream is None:
            raise AttributeError(name)
        return getattr(self._stream, name)


def open_log(log_dir: str):
    """打开（必要时先轮换）日志文件，返回 (文件对象, 路径)；打不开时返回 (None, 路径)。"""
    path = os.path.join(log_dir, NAME)
    try:
        os.makedirs(log_dir, exist_ok=True)
        if os.path.isfile(path) and os.path.getsize(path) > MAX_BYTES:
            try:
                os.replace(path, path + ".old")
            except OSError:  # 另一个助手进程开着这个文件：接着往后写
                pass
        return open(path, "a", encoding="utf-8", errors="replace"), path
    except OSError:
        return None, path


def header() -> str:
    kind = "免安装版" if paths.FROZEN else "源码运行"
    args = " ".join(sys.argv[1:]) or "（无参数）"
    return (f"===== {time.strftime('%Y-%m-%d %H:%M:%S')} 启动 迷乱奇境助手 v{__version__}（{kind}）"
            f" 参数：{args}  Python {platform.python_version()}  {platform.platform()} =====\n")


def start() -> str | None:
    """把 stdout、stderr 同时写进 logs/helper.log（未捕获的报错也会进去）。返回日志路径；写不了时返回 None。
    原来的 stdout / stderr 是 None（没有命令行窗口）时只写文件。"""
    f, path = open_log(paths.LOG_DIR)
    if f is None:
        return None
    try:
        f.write("\n" + header())
        f.flush()
    except OSError:
        return None
    lock, state = threading.Lock(), {"bol": True}
    sys.stdout = Tee(sys.stdout, f, lock, state)
    sys.stderr = Tee(sys.stderr, f, lock, state)
    return path
