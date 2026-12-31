"""全局快捷键（Windows）。

后台线程里用 RegisterHotKey 注册，按下后放进队列，悬浮窗定时取出处理（Tk 只能在自己的线程里操作）。
游戏在前台时也能用。被其他程序占用的组合会注册失败，记在 status 里，可以在 data/config.json 的 hotkeys 里改。
非 Windows 平台什么都不做。
"""
from __future__ import annotations

import queue
import re
import sys
import threading

IS_WIN = sys.platform == "win32"
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
WM_HOTKEY, WM_QUIT, WM_USER, PM_NOREMOVE = 0x0312, 0x0012, 0x0400, 0
DEFAULTS = {"toggle": "ctrl+alt+f9", "hide": "ctrl+alt+f10", "click_through": "ctrl+alt+f11",
            "shuffle": "ctrl+alt+f8"}
LABELS = {"toggle": "展开/收起面板", "hide": "隐藏/显示悬浮窗", "click_through": "面板鼠标穿透",
          "shuffle": "神秘洗牌追踪 / 棋盘"}

if IS_WIN:
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    _user32.RegisterHotKey.restype = wintypes.BOOL
    _user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    _user32.GetMessageW.restype = ctypes.c_int
    _user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
                                     wintypes.UINT]
    _user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]


def parse(spec: str) -> tuple[int, int] | None:
    """'ctrl+alt+f9' → (修饰键, 虚拟键码)。写法不对、或者没有修饰键（单键会和游戏操作冲突）时返回 None。"""
    if not isinstance(spec, str):
        return None
    mods, vk = 0, None
    for part in re.split(r"\s*\+\s*", spec.strip().lower()):
        if part in ("ctrl", "control"):
            mods |= MOD_CONTROL
        elif part == "alt":
            mods |= MOD_ALT
        elif part == "shift":
            mods |= MOD_SHIFT
        elif part == "win":
            mods |= MOD_WIN
        elif re.fullmatch(r"f(?:[1-9]|1\d|2[0-4])", part) and vk is None:
            vk = 0x70 + int(part[1:]) - 1
        elif re.fullmatch(r"[a-z0-9]", part) and vk is None:
            vk = ord(part.upper())
        else:
            return None
    if vk is None or not mods:
        return None
    return mods, vk


def pretty(spec: str) -> str:
    """'ctrl+alt+f9' → 'Ctrl+Alt+F9'。"""
    parts = re.split(r"\s*\+\s*", spec.strip().lower())
    return "+".join(p.upper() if len(p) == 1 or re.fullmatch(r"f\d+", p) else p.capitalize() for p in parts)


class Hotkeys:
    def __init__(self, specs: dict[str, str] | None = None, log=print):
        self.log = log
        merged = dict(DEFAULTS)
        for k, v in (specs or {}).items():
            if k in DEFAULTS and isinstance(v, str):
                merged[k] = v
        self.specs = merged
        self.events: queue.SimpleQueue = queue.SimpleQueue()
        self.status: dict[str, dict] = {k: {"keys": pretty(v), "label": LABELS[k], "ok": False}
                                        for k, v in merged.items()}
        self._thread_id = 0
        self._ready = threading.Event()
        if IS_WIN:
            threading.Thread(target=self._run, daemon=True, name="hotkeys").start()
            self._ready.wait(2)

    def _run(self) -> None:
        msg = wintypes.MSG()
        # 先建好本线程的消息队列，关闭时 PostThreadMessage 才能送达
        _user32.PeekMessageW(ctypes.byref(msg), None, WM_USER, WM_USER, PM_NOREMOVE)
        self._thread_id = _kernel32.GetCurrentThreadId()
        ids: dict[int, str] = {}
        for i, (name, spec) in enumerate(self.specs.items(), start=1):
            parsed = parse(spec)
            ok = bool(parsed) and bool(_user32.RegisterHotKey(None, i, parsed[0] | MOD_NOREPEAT, parsed[1]))
            self.status[name]["ok"] = ok
            if ok:
                ids[i] = name
            elif not parsed:
                self.log(f"快捷键写法看不懂：{spec!r}（{LABELS[name]}），例：ctrl+alt+f9")
            else:
                self.log(f"快捷键 {pretty(spec)}（{LABELS[name]}）注册失败，可能被其他程序占用；"
                         f"可以在 data/config.json 的 hotkeys 里换一个。")
        self._ready.set()
        try:
            while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in ids:
                    self.events.put(ids[msg.wParam])
        finally:
            for i in ids:
                _user32.UnregisterHotKey(None, i)

    def take(self) -> list[str]:
        out = []
        while True:
            try:
                out.append(self.events.get_nowait())
            except queue.Empty:
                return out

    def close(self) -> None:
        if IS_WIN and self._thread_id:
            _user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
