"""命令行窗口（控制台）和无控制台运行的处理。

免安装版按无控制台程序打包（PyInstaller --noconsole），源码运行时 启动助手.bat 用 pythonw 启动，
所以平时根本没有命令行窗口，游戏里不会弹出黑框，也不占任务栏和 Alt+Tab。这时 sys.stdout、sys.stderr 是 None，
所有输出只写进 logs/helper.log（runlog.Tee 允许原来的输出是 None）。

- 在 PowerShell / 命令提示符里带 --check 等参数运行无控制台的 exe 时，挂到启动它的那个终端上（AttachConsole），
  结果照样显示在终端里。
- 没有终端可显示、又启动失败时，用系统对话框（MessageBoxW）说明原因和日志位置，不会一声不响地退出。
- 有命令行窗口、而且窗口只属于本进程（比如双击 run.py）时，悬浮图标出来后把窗口彻底隐藏（SW_HIDE），
  不留在任务栏和窗口切换列表里；以前只最小化（SW_MINIMIZE），游戏切窗时还可能被弹出来。
  用户自己打开的终端（里面还有 cmd / powershell 进程）绝不隐藏。

非 Windows 平台上这些函数安全地什么都不做。
"""
from __future__ import annotations

import io
import sys

IS_WIN = sys.platform == "win32"
SW_HIDE = 0
ATTACH_PARENT_PROCESS = 0xFFFFFFFF  # (DWORD)-1
MB_ICONERROR, MB_ICONINFORMATION = 0x10, 0x40
MB_SETFOREGROUND, MB_TOPMOST = 0x10000, 0x40000
TITLE = "迷乱奇境助手"
# 这些参数的结果要看终端里的输出：无控制台的 exe 从终端带着它们运行时，挂到那个终端上显示
TERMINAL_FLAGS = ("--check", "--rebuild", "--update-tujian", "--update-stats", "--no-float", "--help", "-h")

hidden = False  # 本进程是否已经把自己的命令行窗口隐藏了

if IS_WIN:
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.windll.kernel32
    _kernel32.GetConsoleWindow.argtypes = []
    _kernel32.GetConsoleWindow.restype = wintypes.HWND
    _kernel32.GetConsoleProcessList.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
    _kernel32.GetConsoleProcessList.restype = wintypes.DWORD
    _kernel32.AttachConsole.argtypes = [wintypes.DWORD]
    _kernel32.AttachConsole.restype = wintypes.BOOL
    _user32 = ctypes.windll.user32
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wintypes.BOOL
    _user32.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
    _user32.MessageBoxW.restype = ctypes.c_int


class NullWriter(io.TextIOBase):
    """丢掉所有输出。没有命令行窗口、日志文件也打不开时代替 None，任何代码直接 sys.stderr.write 都不会出错。"""

    def write(self, text: str) -> int:
        return len(text)

    def writable(self) -> bool:
        return True


def no_output() -> bool:
    """输出无处显示：pythonw 或 --noconsole 打包的 exe 启动时 sys.stdout / sys.stderr 是 None。"""
    return sys.stdout is None or sys.stderr is None


def wants_terminal(argv: list[str]) -> bool:
    """命令行里有没有要看终端输出的参数（--check、--help 等）。"""
    return any(a in TERMINAL_FLAGS or a.split("=", 1)[0] in TERMINAL_FLAGS for a in argv)


def attach_parent() -> bool:
    """无控制台运行、而且是从终端启动的：挂到那个终端上，把 None 的 stdout / stderr 换成它。
    双击启动时（父进程资源管理器没有控制台）AttachConsole 失败，返回 False，什么都不改。"""
    if not IS_WIN or not no_output():
        return False
    try:
        if not _kernel32.AttachConsole(ATTACH_PARENT_PROCESS):
            return False
        # CONOUT$ 由 Python 按控制台打开（_WindowsConsoleIO），中文按 UTF-8 写入不会乱码
        out = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
    except (OSError, AttributeError):
        return False
    if sys.stdout is None:
        sys.stdout = out
    if sys.stderr is None:
        sys.stderr = out
    out.write("\n")  # 终端不会等无控制台程序，提示符已经打出来了：换一行再输出
    return True


def fill_streams() -> None:
    """仍然是 None 的 stdout / stderr 换成 NullWriter。"""
    if sys.stdout is None:
        sys.stdout = NullWriter()
    if sys.stderr is None:
        sys.stderr = NullWriter()


def console_window() -> int | None:
    if not IS_WIN:
        return None
    return _kernel32.GetConsoleWindow() or None


def process_count() -> int:
    """和本进程共用同一个命令行窗口的进程数；没有命令行窗口时是 0。
    双击 run.py 时是 1（只有本进程）；在自己打开的终端里运行时至少是 2（还有 cmd / powershell）。"""
    if not IS_WIN:
        return 0
    procs = (wintypes.DWORD * 8)()
    return int(_kernel32.GetConsoleProcessList(procs, 8))  # 缓冲区不够大时也返回实际进程数


def own_console() -> bool:
    """有命令行窗口，而且只属于本进程（窗口是专门给本进程开的，隐藏它不影响别人）。"""
    return bool(console_window()) and 0 < process_count() <= 1


def hide() -> str:
    """悬浮图标出来后处理命令行窗口，返回：
    hidden = 本进程独占的窗口，已经彻底隐藏（不在任务栏、窗口切换列表里，游戏切窗时也不会弹出来）；
    shared = 用户自己打开的终端，不隐藏；none = 没有命令行窗口（pythonw、免安装版双击启动）。"""
    global hidden
    hwnd = console_window()
    if not hwnd:
        return "none"
    if not own_console():
        return "shared"
    _user32.ShowWindow(hwnd, SW_HIDE)
    hidden = True
    return "hidden"


def message_box(text: str, error: bool = True) -> None:
    """系统对话框，等用户点「确定」。只在没有终端可显示时使用；非 Windows 上什么都不做。"""
    if not IS_WIN:
        return
    flags = (MB_ICONERROR | MB_TOPMOST if error else MB_ICONINFORMATION) | MB_SETFOREGROUND
    try:
        _user32.MessageBoxW(None, text, TITLE, flags)
    except (OSError, AttributeError):
        pass
