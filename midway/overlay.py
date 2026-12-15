"""窗口相关的 Windows 小工具：打开详情小窗、置顶、悬浮窗样式、显示器工作区、Dota 2 显示模式检测。

Dota 2 用「无边框窗口」或「窗口化」（带标题栏和边框的普通窗口）时，悬浮窗和商店框都能盖在游戏上面；
只有「独占全屏」下任何窗口都盖不上去。非 Windows 平台上这些函数安全地什么都不做。
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys
import webbrowser

from . import console, kv, paths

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
    _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _user32.SetForegroundWindow.restype = wintypes.BOOL
    _user32.IsWindow.argtypes = [wintypes.HWND]
    _user32.IsWindow.restype = wintypes.BOOL
    _user32.BringWindowToTop.argtypes = [wintypes.HWND]
    _user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    _user32.AttachThreadInput.restype = wintypes.BOOL
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF, ctypes.c_ubyte, wintypes.DWORD]
    _user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL
    _user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.MonitorFromWindow.restype = wintypes.HMONITOR
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _kernel32 = ctypes.windll.kernel32
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                     ctypes.POINTER(wintypes.DWORD)]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.GetCurrentThreadId.restype = wintypes.DWORD

HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_FRAMECHANGED = 0x0001, 0x0002, 0x0010, 0x0020
GWL_EXSTYLE, GWL_STYLE = -20, -16
WS_CAPTION = 0x00C00000  # 标题栏（WS_BORDER | WS_DLGFRAME）
QUNS_RUNNING_D3D_FULL_SCREEN = 3  # SHQueryUserNotificationState：有程序在独占全屏运行
# Dota 2 的三种显示模式；「无边框窗口」和「窗口化」都支持，只有独占全屏盖不上去
DISPLAY_NAMES = {"borderless": "无边框窗口", "windowed": "窗口化", "fullscreen": "独占全屏"}
WS_EX_TOPMOST, WS_EX_TOOLWINDOW, WS_EX_APPWINDOW, WS_EX_NOACTIVATE = 0x8, 0x80, 0x40000, 0x08000000
WS_EX_TRANSPARENT, WS_EX_LAYERED, LWA_COLORKEY, LWA_ALPHA = 0x20, 0x80000, 0x1, 0x2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DOTA_WINDOW_TITLE = "Dota 2"
DWMWA_CLOAKED = 14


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


def popen_flags() -> int:
    """启动外部程序用的 creationflags：Windows 上加 CREATE_NO_WINDOW，被启动的程序万一是控制台程序
    （比如 PATH 里的 msedge 其实是个 .cmd / 控制台包装），也不会在游戏上面闪一下黑框。其他平台为 0。"""
    return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if IS_WIN else 0


def open_window(url: str, size=(460, 900)) -> str:
    """优先用 Edge/Chrome 应用模式打开独立小窗；找不到时用默认浏览器。返回使用的方式。"""
    exe = _browser_exe()
    if exe:
        try:
            subprocess.Popen([exe, f"--app={url}", f"--window-size={size[0]},{size[1]}"],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=popen_flags())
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
    """开启按显示器的 DPI 感知（Per-Monitor V2）。必须在创建 Tk 窗口前调用。
    这样窗口坐标、游戏客户区、截屏全部是真实的物理像素：窗口化的游戏放在缩放比例不同的副屏上时，
    系统不会把坐标按主屏缩放「虚拟化」，商店框不会画歪，悬浮窗也不会被拉伸发糊。老系统依次退回到旧的接口。"""
    if not IS_WIN:
        return
    try:
        if _user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
            return
    except (AttributeError, OSError):
        pass
    for level in (2, 1):  # PROCESS_PER_MONITOR_DPI_AWARE、PROCESS_SYSTEM_DPI_AWARE
        try:
            if ctypes.windll.shcore.SetProcessDpiAwareness(level) == 0:
                return
        except (AttributeError, OSError):
            break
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


def focus_style(ex: int, focusable: bool) -> int:
    """扩展样式里 WS_EX_NOACTIVATE 的开关：focusable=True 时去掉（窗口能被激活、接收键盘和输入法），
    False 时加回（点击不抢焦点）。其他位（置顶、工具窗口、分层、穿透）原样保留。纯函数，便于测试。"""
    return (ex & ~WS_EX_NOACTIVATE) if focusable else (ex | WS_EX_NOACTIVATE)


def allow_focus(hwnd: int | None, on: bool, opacity=None) -> bool:
    """临时允许 / 恢复禁止悬浮窗获得键盘焦点（切换 WS_EX_NOACTIVATE）。
    on=True：去掉 WS_EX_NOACTIVATE 并把窗口激活到前台（玩家刚点了窗口，系统允许本进程设前台），
    这样搜索框能打英文和中文（含输入法）；on=False：加回 WS_EX_NOACTIVATE，之后点击又不抢游戏焦点。
    两种情况都重新置顶；是分层窗口时按当前不透明度 opacity 重设分层属性，不会变回完全不透明。返回是否处理了。"""
    if not (IS_WIN and hwnd):
        return False
    ex = _user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    want = focus_style(ex, on)
    if want != ex:
        _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, want)
    _user32.SetWindowPos(hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0,
                         SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED)
    if opacity is not None and want & WS_EX_LAYERED:
        _user32.SetLayeredWindowAttributes(hwnd, *layered_attrs(opacity))
    if on:
        activate(hwnd)
    return True


def activate(hwnd: int | None) -> bool:
    """把窗口设为前台窗口（激活）；窗口已经不在了、或者系统不允许时返回 False。"""
    if not (IS_WIN and hwnd) or not _user32.IsWindow(hwnd):
        return False
    if _user32.SetForegroundWindow(hwnd) and _user32.GetForegroundWindow() == hwnd:
        return True
    # 系统的前台锁有时不让后台进程直接设前台（即使玩家刚点了这个窗口）：
    # 临时把本线程的输入状态和当前前台窗口的线程连起来再设一次，设完马上断开
    fg = _user32.GetForegroundWindow()
    me = _kernel32.GetCurrentThreadId()
    other = _user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = bool(other and other != me and _user32.AttachThreadInput(me, other, True))
    try:
        _user32.BringWindowToTop(hwnd)
        _user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            _user32.AttachThreadInput(me, other, False)
    return _user32.GetForegroundWindow() == hwnd


def foreground_window() -> int | None:
    """当前前台窗口的句柄；非 Windows 时为 None。"""
    if not IS_WIN:
        return None
    return _user32.GetForegroundWindow() or None


def alpha_byte(opacity) -> int:
    """不透明度（0~1）→ SetLayeredWindowAttributes 的 alpha 字节（0~255）。"""
    try:
        v = float(opacity)
    except (TypeError, ValueError):
        return 255
    if v != v:  # NaN
        return 255
    return max(0, min(255, int(round(v * 255))))


def colorref(rgb: tuple[int, int, int]) -> int:
    """(R, G, B) → Windows COLORREF（0x00BBGGRR）。"""
    r, g, b = rgb
    return r | (g << 8) | (b << 16)


def layered_attrs(opacity, key_rgb: tuple[int, int, int] | None = None) -> tuple[int, int, int]:
    """分层窗口要设的 (颜色键, alpha, 标志)。
    有抠色透明（key_rgb，如悬浮圆标的 #ff00fe 四角）时必须 LWA_COLORKEY | LWA_ALPHA 一起设：
    只设 LWA_ALPHA 会把颜色键冲掉，圆标四角露出粉红色。纯函数，便于测试。"""
    a = alpha_byte(opacity)
    if key_rgb is not None:
        return colorref(key_rgb), a, LWA_COLORKEY | LWA_ALPHA
    return 0, a, LWA_ALPHA


def set_opacity(hwnd: int | None, opacity, key_rgb: tuple[int, int, int] | None = None) -> tuple | None:
    """调整窗口不透明度（1.0 = 完全不透明），返回实际设下去的 (颜色键, alpha, 标志)；没设时返回 None。
    不透明度小于 1 时把窗口设成分层窗口；已经是分层窗口（鼠标穿透开过、或者有抠色透明）的，按当前不透明度重设，
    不会被写死成 255。用 Win32 直接设，不用 Tk 的 -alpha：Tk 会按它自己记的颜色键和不透明度重设分层属性。"""
    if not (IS_WIN and hwnd):
        return None
    ex = _user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    a = alpha_byte(opacity)
    if not ex & WS_EX_LAYERED:
        if a >= 255 and key_rgb is None:
            return None  # 普通窗口本来就不透明，不用改成分层窗口
        _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex | WS_EX_LAYERED)
    attrs = layered_attrs(opacity, key_rgb)
    _user32.SetLayeredWindowAttributes(hwnd, *attrs)
    return attrs


def set_click_through(hwnd: int | None, on: bool, opacity=1.0, key_rgb: tuple[int, int, int] | None = None) -> None:
    """鼠标穿透：点击和悬停都落到下面的游戏上。只对分层窗口生效，所以同时设成分层窗口。
    开、关穿透都按当前不透明度 opacity 重设分层属性（分层窗口不设属性时什么都不显示），不会把面板改回完全不透明。"""
    if not (IS_WIN and hwnd):
        return
    ex = _user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    want = (ex | WS_EX_LAYERED | WS_EX_TRANSPARENT) if on else (ex & ~WS_EX_TRANSPARENT)
    if want != ex:
        _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, want)
    if want & WS_EX_LAYERED:
        _user32.SetLayeredWindowAttributes(hwnd, *layered_attrs(opacity, key_rgb))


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


def window_title(hwnd: int | None) -> str:
    if not (IS_WIN and hwnd):
        return ""
    n = _user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    _user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def find_dota_window() -> int | None:
    """Dota 2 的游戏主窗口（不管在不在前台）。先按标题找，找不到时（标题带了别的字样）在可见的顶层窗口里按进程名找。"""
    if not IS_WIN:
        return None
    hwnd = _user32.FindWindowW(None, DOTA_WINDOW_TITLE)
    if hwnd and _is_dota_process(hwnd):
        return hwnd
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        if _user32.IsWindowVisible(h) and _is_dota_process(h) and window_title(h):
            found.append(h)
            return False
        return True

    _user32.EnumWindows(cb, 0)
    return found[0] if found else None


def make_frame_window(hwnd: int | None, key_rgb: tuple[int, int, int]) -> None:
    """商店框的小窗：和悬浮圆标完全一样的置顶、不抢焦点、不进任务栏的抠色透明窗口（悬浮圆标在游戏上面看得见）。
    key_rgb 这个颜色的像素完全透明，鼠标点在透明处直接落到游戏上；只有框线本身挡鼠标。

    以前的版本还加了 WS_EX_TRANSPARENT（整窗鼠标穿透）和 SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)
    （不进截屏）。实测 4K 无边框 Dota 2 里一个框都看不见；这两样是框窗口和看得见的圆标仅有的区别，所以都去掉了。
    不进截屏也让助手没法截屏确认框到底显示出来没有。框画在图标外面一圈，被截进画面不影响认图标。"""
    if not (IS_WIN and hwnd):
        return
    ex = _user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    want = (ex | WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST) & ~(WS_EX_APPWINDOW |
                                                                                           WS_EX_TRANSPARENT)
    if want != ex:
        _user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, want)
    # 商店框不跟悬浮窗的不透明度走：始终不透明，只抠掉颜色键
    _user32.SetLayeredWindowAttributes(hwnd, colorref(key_rgb), 255, LWA_COLORKEY)
    _user32.SetWindowPos(hwnd, wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0,
                         SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED)


def describe_window(hwnd: int | None) -> str:
    """排查用：窗口是否可见、位置、置顶 / 穿透 / 分层、有没有被系统隐藏（DWM cloak）。"""
    if not (IS_WIN and hwnd):
        return "没有窗口"
    r = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    ex = _user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    cloaked = wintypes.DWORD(0)
    try:
        ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), 4)
    except (AttributeError, OSError):
        pass
    flags = [name for bit, name in ((WS_EX_TOPMOST, "置顶"), (WS_EX_TRANSPARENT, "穿透"), (WS_EX_LAYERED, "分层"))
             if ex & bit]
    return (f"{'可见' if _user32.IsWindowVisible(hwnd) else '不可见'} {r.left},{r.top} "
            f"{r.right - r.left}×{r.bottom - r.top} {'/'.join(flags) or '普通'}"
            + (f" 被系统隐藏({cloaked.value})" if cloaked.value else ""))


def z_above(a: int | None, b: int | None) -> bool | None:
    """窗口 a 是否在窗口 b 上面（按系统的窗口叠放顺序）；找不到时返回 None。"""
    if not (IS_WIN and a and b):
        return None
    order: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        order.append(hwnd)
        return len(order) < 4096

    _user32.EnumWindows(cb, 0)  # 从最上面往下
    if a not in order or b not in order:
        return None
    return order.index(a) < order.index(b)


def window_pid(hwnd: int | None) -> int:
    """窗口所属进程的 ID；查不到时为 0。"""
    if not (IS_WIN and hwnd):
        return 0
    pid = wintypes.DWORD()
    if not _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
        return 0
    return int(pid.value or 0)


# 前台窗口的四种情况（foreground_kind）：
#   dota  = Dota 2 的窗口（含它弹出的子窗口、输入法候选框之类同进程窗口）
#   self  = 助手自己的窗口（悬浮面板搜索框临时拿到焦点、详情小窗）
#   none  = 系统正在切换焦点，前台暂时是空的（Alt+Tab、Steam 通知、全屏切换的一瞬间）
#   other = 别的程序
FRONT_KINDS = ("dota", "self")


def foreground_kind(fg: int | None = None) -> str:
    """按前台窗口判断现在是谁在前台（见上面四种情况）。fg 不传时取当前前台窗口。"""
    if not IS_WIN:
        return "none"
    fg = fg if fg is not None else (_user32.GetForegroundWindow() or 0)
    if not fg:
        return "none"
    if _is_dota_process(fg):
        return "dota"
    if window_pid(fg) == os.getpid() or WINDOW_TITLE in window_title(fg):
        return "self"
    return "other"


def dota_focus() -> tuple[bool, str]:
    """(Dota 2 在运行, 前台是谁：dota / self / none / other)。悬浮窗按这个做「切出游戏自动隐藏」的防抖。"""
    if not IS_WIN:
        return False, "none"
    kind = foreground_kind()
    if kind == "dota":
        return True, kind
    return bool(find_dota_window()), kind


def dota_state() -> tuple[bool, bool]:
    """(Dota 2 在运行, Dota 2 在前台)。按进程名 dota2.exe 判断前台窗口；
    认不出游戏窗口时返回「没在运行」，调用方就不会因此隐藏悬浮窗。
    前台是助手自己的窗口（本进程的悬浮面板，或标题含「迷乱奇境助手」的详情小窗）时也算在前台：
    点悬浮面板的搜索框、窗口化游戏旁边并排开着详情页点过去看一眼时，悬浮窗不会跟着消失又出现。
    这里只看这一瞬间；悬浮窗实际用的是带防抖的 dota_focus + floater.FrontGate。"""
    running, kind = dota_focus()
    return running, running and kind in FRONT_KINDS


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


def minimize_console() -> str:
    """兼容旧名字：现在是把本进程独占的命令行窗口彻底隐藏（SW_HIDE），用户自己的终端不动。见 console.hide。"""
    return console.hide()


def own_console() -> bool:
    """命令行窗口是不是只属于本进程（见 console.own_console）。"""
    return console.own_console()


# ---------------------------------------------------------------- Dota 2 显示模式

def parse_video(cfg: dict) -> str:
    """video.txt 的设置 → fullscreen（独占全屏）/ borderless（无边框窗口）/ windowed（窗口化）。"""
    def on(key):
        return str(cfg.get(key, "0")).strip() == "1"

    if on("setting.fullscreen"):
        return "fullscreen"
    return "borderless" if on("setting.nowindowborder") else "windowed"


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
    except (OSError, ValueError):
        return None
    return parse_video(next((v for v in data.values() if isinstance(v, dict)), {}))


def classify_window(style: int, exclusive: bool) -> str:
    """按窗口样式判断显示模式：有标题栏 = 窗口化；没有 = 无边框窗口（有的无边框窗口也带可拖动的边框，不算窗口化）；
    系统报告有程序在独占全屏（exclusive）= 独占全屏。"""
    if exclusive:
        return "fullscreen"
    if (style & WS_CAPTION) == WS_CAPTION:
        return "windowed"
    return "borderless"


def live_display_mode(hwnd: int | None = None) -> str | None:
    """看正在运行的 Dota 2 窗口判断显示模式；没开游戏、或游戏最小化了看不出来时返回 None。
    独占全屏只有游戏在前台时才看得出来（切出去时游戏会最小化），所以不在前台时只区分窗口化 / 无边框。"""
    if not IS_WIN:
        return None
    hwnd = hwnd or find_dota_window()
    if not hwnd or _user32.IsIconic(hwnd):
        return None
    style = _user32.GetWindowLongPtrW(hwnd, GWL_STYLE)
    exclusive = False
    if _user32.GetForegroundWindow() == hwnd:
        state = ctypes.c_int(0)
        try:
            if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0:
                exclusive = state.value == QUNS_RUNNING_D3D_FULL_SCREEN
        except (AttributeError, OSError):
            pass
    return classify_window(style, exclusive)


def display_mode() -> str | None:
    """优先看正在运行的游戏窗口，没开游戏时读 video.txt。"""
    return live_display_mode() or dota_display_mode()


def display_note(mode: str | None) -> str | None:
    """只有独占全屏需要提示；无边框窗口和窗口化都正常支持。"""
    if mode != "fullscreen":
        return None
    return ("Dota 2 现在是「独占全屏」显示模式，悬浮窗和商店框会被游戏挡住：设置 → 视频 → 显示模式 "
            "改成「无边框窗口」或「窗口化」（两种都支持）。")
