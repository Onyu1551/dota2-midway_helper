"""截取屏幕上的一块画面（GDI BitBlt），只用 ctypes。

截到的是屏幕上正在显示的内容，和按 PrintScreen 一样；不读游戏内存。Dota 2 用「无边框窗口」或「窗口化」都可以，
独占全屏时截到的可能是黑的（悬浮窗也盖不上去）。非 Windows 平台上函数都返回 None。

坐标全部是屏幕物理像素（overlay.set_dpi_aware 开了按显示器的 DPI 感知）。窗口化时只截客户区（游戏画面），
不含标题栏和边框；客户区左上角可以在副屏的负坐标上，也可以有一部分拖出了屏幕。
"""
from __future__ import annotations

import ctypes
import sys

from .shopscan import Image

IS_WIN = sys.platform == "win32"
SRCCOPY = 0x00CC0020
MIN_W, MIN_H = 640, 360  # 游戏画面比这还小时商店图标太小，不读屏
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
BI_RGB, DIB_RGB_COLORS = 0, 0

if IS_WIN:
    from ctypes import wintypes

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                    ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

    _user32 = ctypes.windll.user32
    _gdi32 = ctypes.windll.gdi32
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetClientRect.restype = wintypes.BOOL
    _user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    _user32.ClientToScreen.restype = wintypes.BOOL
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int
    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
                                        ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD]
    _gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    _gdi32.BitBlt.restype = wintypes.BOOL
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.DeleteDC.restype = wintypes.BOOL
    _gdi32.GdiFlush.restype = wintypes.BOOL


def client_rect(hwnd: int | None) -> tuple[int, int, int, int] | None:
    """窗口客户区（游戏画面，不含窗口化时的标题栏和边框）在屏幕上的位置和大小：(x, y, 宽, 高)，物理像素。
    窗口最小化或拿不到时返回 None。"""
    if not (IS_WIN and hwnd) or _user32.IsIconic(hwnd):
        return None
    r = wintypes.RECT()
    if not _user32.GetClientRect(hwnd, ctypes.byref(r)):
        return None
    p = wintypes.POINT(0, 0)
    if not _user32.ClientToScreen(hwnd, ctypes.byref(p)):
        return None
    w, h = r.right - r.left, r.bottom - r.top
    return (p.x, p.y, w, h) if w > 0 and h > 0 else None


def grab(x: int, y: int, w: int, h: int, ox: int | None = None, oy: int | None = None) -> Image | None:
    """截取屏幕坐标 (x, y, w, h)，返回 BGRA 的 Image；(ox, oy) 是这块图在调用方坐标系里的位置（默认就是屏幕坐标）。"""
    if not IS_WIN or w <= 0 or h <= 0:
        return None
    screen = _user32.GetDC(None)
    if not screen:
        return None
    mem = bmp = old = None
    try:
        mem = _gdi32.CreateCompatibleDC(screen)
        if not mem:
            return None
        bmi = _BITMAPINFO()
        hdr = bmi.bmiHeader
        hdr.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        hdr.biWidth, hdr.biHeight = w, -h  # 负数：从上到下存放
        hdr.biPlanes, hdr.biBitCount, hdr.biCompression = 1, 32, BI_RGB
        bits = ctypes.c_void_p()
        bmp = _gdi32.CreateDIBSection(screen, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
        if not bmp or not bits.value:
            return None
        old = _gdi32.SelectObject(mem, bmp)
        if not _gdi32.BitBlt(mem, 0, 0, w, h, screen, x, y, SRCCOPY):
            return None
        _gdi32.GdiFlush()
        data = ctypes.string_at(bits.value, w * h * 4)
    finally:
        if mem and old:
            _gdi32.SelectObject(mem, old)
        if bmp:
            _gdi32.DeleteObject(bmp)
        if mem:
            _gdi32.DeleteDC(mem)
        _user32.ReleaseDC(None, screen)
    return Image(w, h, data, "bgra", x if ox is None else ox, y if oy is None else oy)


def usable(rect: tuple[int, int, int, int] | None) -> bool:
    """游戏画面够不够大，值得读商店（窗口化时可能被拖得很小）。"""
    return bool(rect) and rect[2] >= MIN_W and rect[3] >= MIN_H


def virtual_screen() -> tuple[int, int, int, int] | None:
    """所有显示器拼起来的范围 (x, y, 宽, 高)；副屏在主屏左边或上面时 x、y 是负数。"""
    if not IS_WIN:
        return None
    w, h = _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN), _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    if w <= 0 or h <= 0:
        return None
    return _user32.GetSystemMetrics(SM_XVIRTUALSCREEN), _user32.GetSystemMetrics(SM_YVIRTUALSCREEN), w, h


def clip_region(x: float, y: float, w: float, h: float, rect: tuple, screen: tuple | None = None):
    """游戏窗口坐标里的一块 (x, y, w, h)，裁到窗口客户区 rect（屏幕坐标）以内，再裁到所有显示器的范围 screen 以内
    （窗口被拖出屏幕边缘的部分截不到）。返回 (屏幕 x, 屏幕 y, 宽, 高, 窗口 x, 窗口 y)，没有交集时返回 None。
    裁掉左边、上边时窗口坐标跟着挪，截到的图仍然按窗口坐标对齐，框不会画歪。"""
    rx, ry, rw, rh = rect
    x0, y0 = max(0, int(x)), max(0, int(y))
    x1, y1 = min(rw, int(x) + int(w)), min(rh, int(y) + int(h))
    if screen:
        sx, sy, sw, sh = screen
        x0, y0 = max(x0, sx - rx), max(y0, sy - ry)
        x1, y1 = min(x1, sx + sw - rx), min(y1, sy + sh - ry)
    if x1 <= x0 or y1 <= y0:
        return None
    return rx + x0, ry + y0, x1 - x0, y1 - y0, x0, y0


def window_grabber(rect: tuple[int, int, int, int], screen: tuple | None = None, grab_fn=None):
    """返回 grab(x, y, w, h)：按游戏窗口坐标截图（超出窗口、超出屏幕的部分裁掉），给 shopscan.Scanner 用。"""
    screen = screen or virtual_screen()
    grab_fn = grab_fn or grab

    def g(x: int, y: int, w: int, h: int) -> Image | None:
        r = clip_region(x, y, w, h, rect, screen)
        if r is None:
            return None
        sx, sy, cw, ch, ox, oy = r
        return grab_fn(sx, sy, cw, ch, ox=ox, oy=oy)

    return g
