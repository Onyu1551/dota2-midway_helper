"""窗口相关的 Windows 小工具：打开详情小窗、置顶、悬浮窗样式、显示器工作区、Dota 2 显示模式检测。

窗口要盖在游戏上面，Dota 2 需要使用「无边框窗口」显示模式；独占全屏下任何窗口都无法盖在游戏上面。
非 Windows 平台上这些函数安全地什么都不做。
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys
import webbrowser

from . import kv, paths

WINDOW_TITLE = "迷乱奇境助手"
IS_WIN = sys.platform == "win32"

if IS_WIN:
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.windll.user32
    _user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, wintypes.UINT]
    _user32.SetWindowPos.restype = wintypes.BOOL
    _user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetAncestor.restype = wintypes.HWND
    _user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    _user32.MonitorFromPoint.restype = wintypes.HMONITOR

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    _user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
    _user32.GetMonitorInfoW.restype = wintypes.BOOL
    _user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    _user32.FindWindowW.restype = wintypes.HWND
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF, ctypes.c_ubyte, wintypes.DWORD]
    _user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
    _user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    _kernel32 = ctypes.windll.kernel32
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                     ctypes.POINTER(wintypes.DWORD)]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x0001, 0x0002, 0x0010, 0x0020
GWL_EXSTYLE = -20
WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_APPWINDOW, WS_EX_NOACTIVATE = 0x8, 0x80, 0x40000, 0x08000000
WS_EX_TRANSPARENT, WS_EX_LAYERED, LWA_COLORKEY, LWA_ALPHA = 0x20, 0x80000, 0x1, 0x2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DOTA_WINDOW_TITLE = "Dota 2"
WDA_EXCLUDEFROMCAPTURE = 0x11
EXCLUDE_MIN_BUILD = 19041  # Windows 10 2004


# ---------------------------------------------------------------- 详情小窗

def _browser_exe() -> str | None:
    cands = []
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            cands.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
            cands.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
    for c in cands:
        if os.path.isfile(c):
            return c
    return shutil.which("msedge") or shutil.which("chrome")


def open_window(url: str, size=(460, 900)) -> str:
    """优先用 Edge/Chrome 应用模式打开独立小窗；找不到时用默认浏览器。返回使用的方式。"""
    exe = _browser_exe()
    if exe:
        try:
            subprocess.Popen([exe, f"--app={url}", f"--window-size={size[0]},{size[1]}"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return os.path.basename(exe)
        except OSError:
            pass
    webbrowser.open(url)
    return "默认浏览器"


def set_topmost(on: bool, title: str = WINDOW_TITLE) -> int:
    """把标题包含 title 的可见顶层窗口设为置顶/取消置顶，返回处理的窗口数。"""
    if not IS_WIN:
        return 0
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if _user32.IsWindowVisible(hwnd):
            n = _user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                _user32.GetWindowTextW(hwnd, buf, n + 1)
                if title in buf.value:
                    found.append(hwnd)
        return True

    _user32.EnumWindows(cb, 0)
    insert_after = wintypes.HWND(HWND_TOPMOST if on else HWND_NOTOPMOST)
    return sum(1 for hwnd in found
               if _user32.SetWindowPos(hwnd, insert_after, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE))


# ---------------------------------------------------------------- 悬浮窗

def set_dpi_aware() -> None:
    """开启 DPI 感知，避免高缩放（如 4K 150%）下悬浮窗被系统拉伸发糊。必须在创建 Tk 窗口前调用。"""
    if not IS_WIN:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # PROCESS_SYSTEM_DPI_AWARE
    except (AttributeError, OSError):
        try:
            _user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def root_hwnd(widget) -> int | None:
    """取 Tk 窗口对应的顶层 HWND。"""
    if not IS_WIN:
        return None
    return _user32.GetAncestor(widget.winfo_id(), 2) or None  # GA_ROOT


def make_overlay_window(widget) -> int | None:
    """置顶、不在任务栏显示、点击时不抢走游戏的焦点。返回 HWND。"""
    hwnd = root_hwnd(widget)
    if not hwnd:
        return None
    ex = _user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    want = (ex | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST) & ~WS_EX_APPWINDOW
    if want != ex:
        _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, want)
    _user32.SetWindowPos(hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0,
                         SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED)
    return hwnd


def set_click_through(hwnd: int | None, on: bool) -> None:
    """鼠标穿透：点击和悬停都落到下面的游戏上。只对分层窗口生效，所以同时设成不透明的分层窗口。"""
    if not (IS_WIN and hwnd):
        return
    ex = _user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    want = (ex | WS_EX_LAYERED | WS_EX_TRANSPARENT) if on else (ex & ~WS_EX_TRANSPARENT)
    if want != ex:
        _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, want)
    if on:  # 分层窗口要设一次不透明度，否则什么都不显示
        _user32.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA)


_proc_names: dict[int, str] = {}  # 进程 ID → 可执行文件名（小写），前台窗口每 0.25 秒查一次，缓存起来


def window_process(hwnd: int | None) -> str:
    """窗口所属进程的可执行文件名（小写，如 dota2.exe）；查不到时返回空字符串。"""
    if not (IS_WIN and hwnd):
        return ""
    pid = wintypes.DWORD()
    if not _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or not pid.value:
        return ""
    if pid.value in _proc_names:
        return _proc_names[pid.value]
    name = ""
    h = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if h:
        try:
            n = wintypes.DWORD(1024)
            buf = ctypes.create_unicode_buffer(n.value)
            if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                name = os.path.basename(buf.value).lower()
        finally:
            _kernel32.CloseHandle(h)
    if len(_proc_names) > 64:
        _proc_names.clear()
    _proc_names[pid.value] = name
    return name


def _is_dota_process(hwnd: int) -> bool:
    return window_process(hwnd) == "dota2.exe"


def foreground_dota() -> int | None:
    """Dota 2 在前台时返回它的窗口句柄，否则返回 None。"""
    if not IS_WIN:
        return None
    fg = _user32.GetForegroundWindow()
    return fg if fg and _is_dota_process(fg) else None


def windows_build() -> int:
    """Windows 的内部版本号（比如 19045、26100）；拿不到时返回 0。"""
    try:
        v = sys.getwindowsversion()
    except AttributeError:
        return 0
    pv = getattr(v, "platform_version", None)  # 真实版本，不受程序兼容性清单影响
    return int(pv[2] if pv else v.build)


def exclude_from_capture(hwnd: int | None) -> bool:
    """让窗口不出现在截屏和录屏里（WDA_EXCLUDEFROMCAPTURE），商店读屏就截不到助手自己画的框。
    Windows 10 2004 之前没有这个效果，这个值会被当成 WDA_MONITOR：截屏里变成一块黑，反而盖住下面的图标，
    所以旧系统上不设。系统不让设时也不报错。返回是否设上了。"""
    if not (IS_WIN and hwnd) or windows_build() < EXCLUDE_MIN_BUILD:
        return False
    try:
        return bool(_user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
    except (AttributeError, OSError):
        return False


def set_passthrough(hwnd: int | None, key_rgb: tuple[int, int, int]) -> None:
    """抠色透明的小窗（商店框）：鼠标穿透、不抢焦点、不进任务栏、不进截屏；key_rgb 这个颜色的像素完全透明。"""
    if not (IS_WIN and hwnd):
        return
    ex = _user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    want = (ex | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST) \
        & ~WS_EX_APPWINDOW
    if want != ex:
        _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, want)
    r, g, b = key_rgb
    _user32.SetLayeredWindowAttributes(hwnd, r | (g << 8) | (b << 16), 255, LWA_COLORKEY)
    _user32.SetWindowPos(hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0,
                         SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED)
    exclude_from_capture(hwnd)


def dota_state() -> tuple[bool, bool]:
    """(Dota 2 在运行, Dota 2 在前台)。按进程名 dota2.exe 判断前台窗口；
    认不出游戏窗口时返回「没在运行」，调用方就不会因此隐藏悬浮窗。"""
    if not IS_WIN:
        return False, False
    fg = _user32.GetForegroundWindow()
    if fg and _is_dota_process(fg):
        return True, True
    hwnd = _user32.FindWindowW(None, DOTA_WINDOW_TITLE)
    return bool(hwnd and _is_dota_process(hwnd)), False


def keep_topmost(hwnd: int | None) -> None:
    if IS_WIN and hwnd:
        _user32.SetWindowPos(hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0,
                             SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)


def work_area(x: int, y: int) -> tuple[int, int, int, int] | None:
    """点 (x, y) 所在显示器的工作区（去掉任务栏）：(left, top, right, bottom)。"""
    if not IS_WIN:
        return None
    hmon = _user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2)  # MONITOR_DEFAULTTONEAREST
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    if not hmon or not _user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return None
    r = mi.rcWork
    return r.left, r.top, r.right, r.bottom


def point_visible(x: int, y: int) -> bool:
    """点是否落在某个显示器上（用于校验上次保存的位置，比如拔掉副屏之后）。"""
    if not IS_WIN:
        return True
    return bool(_user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 0))  # MONITOR_DEFAULTTONULL


def minimize_console() -> None:
    """把启动助手的命令行窗口最小化（只在双击 启动助手.bat 或 exe 时使用）。"""
    if IS_WIN:
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            _user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE


def own_console() -> bool:
    """命令行窗口是不是只属于本进程：双击 exe 启动时是；在命令提示符里运行时不是（还有 cmd 自己）。"""
    if not IS_WIN:
        return False
    procs = (wintypes.DWORD * 4)()
    return ctypes.windll.kernel32.GetConsoleProcessList(procs, 4) == 1


# ---------------------------------------------------------------- Dota 2 设置

def dota_display_mode() -> str | None:
    """读取最近使用的 Dota 2 账号的 video.txt：返回 fullscreen / borderless / windowed，读不到返回 None。"""
    s = paths.steam_dir()
    if not s:
        return None
    files = glob.glob(os.path.join(s, "userdata", "*", "570", "local", "cfg", "video.txt"))
    if not files:
        return None
    latest = max(files, key=os.path.getmtime)
    try:
        data = kv.load_file(latest)
    except OSError:
        return None
    cfg = next((v for v in data.values() if isinstance(v, dict)), {})
    if str(cfg.get("setting.fullscreen", "0")).strip() == "1":
        return "fullscreen"
    if str(cfg.get("setting.nowindowborder", "0")).strip() == "1":
        return "borderless"
    return "windowed"
