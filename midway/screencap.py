"""截取屏幕上的一块画面（GDI BitBlt），只用 ctypes。

截到的是屏幕上正在显示的内容，和按 PrintScreen 一样；不读游戏内存。Dota 2 要用「无边框窗口」或「窗口」模式，
独占全屏时截到的可能是黑的（悬浮窗本来也要求无边框窗口）。非 Windows 平台上函数都返回 None。
"""
from __future__ import annotations

import ctypes
import sys

from .shopscan import Image

IS_WIN = sys.platform == "win32"
SRCCOPY = 0x00CC0020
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
    """窗口客户区（游戏画面）在屏幕上的位置和大小：(x, y, 宽, 高)。窗口最小化或拿不到时返回 None。"""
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


def window_grabber(rect: tuple[int, int, int, int]):
    """返回 grab(x, y, w, h)：按游戏窗口坐标截图（超出窗口的部分裁掉），给 shopscan.Scanner 用。"""
    rx, ry, rw, rh = rect

    def g(x: int, y: int, w: int, h: int) -> Image | None:
        x0, y0 = max(0, int(x)), max(0, int(y))
        x1, y1 = min(rw, int(x) + int(w)), min(rh, int(y) + int(h))
        if x1 <= x0 or y1 <= y0:
            return None
        return grab(rx + x0, ry + y0, x1 - x0, y1 - y0, ox=x0, oy=y0)

    return g
