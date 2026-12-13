"""收不到游戏数据时的诊断：正在运行的 Dota 2 有没有带上 -gamestateintegration、装在哪个目录、
是不是在写入 GSI 配置之前就打开了。

Steam 不一定马上把改过的启动选项写进设置文件（localconfig.vdf），只读设置文件会误报「没加启动选项」；
游戏开着的时候，直接看游戏进程实际带的启动参数最准。这里只读取进程的程序路径、启动参数和启动时间
（和任务管理器「命令行」一栏看到的一样），不读游戏内存。
diagnose() 是纯函数，进程信息由 processes() 提供，便于测试。非 Windows 平台上 processes() 返回空。
"""
from __future__ import annotations

import glob
import os
import sys
from dataclasses import dataclass

from . import gsi, paths

IS_WIN = sys.platform == "win32"
GAME_EXE = "dota2.exe"
STARTUP_GRACE = 90  # 游戏刚启动时还在加载，这段时间里收不到数据算正常
HEAD = "还没收到游戏数据："


@dataclass
class Proc:
    pid: int
    ppid: int
    name: str
    exe: str | None = None
    cmdline: str | None = None  # 读不到时是 None
    started: float | None = None  # Unix 时间戳


if IS_WIN:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    class _UNICODE_STRING(ctypes.Structure):
        _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort), ("Buffer", ctypes.c_void_p)]

    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _k32.Process32FirstW.restype = wintypes.BOOL
    _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _k32.Process32NextW.restype = wintypes.BOOL
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
    _k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    _k32.GetProcessTimes.restype = wintypes.BOOL
    _ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong,
                                                 ctypes.POINTER(ctypes.c_ulong)]
    _ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    _INVALID_HANDLE = ctypes.c_void_p(-1).value
    _QUERY_LIMITED = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION：只能查询，不能读写进程
    _CMDLINE_INFO = 60  # ProcessCommandLineInformation（Windows 8.1 起）


def _snapshot() -> list[tuple[int, int, str]]:
    """(进程号, 父进程号, 程序名) 列表。"""
    snap = _k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == _INVALID_HANDLE:
        return []
    out = []
    try:
        e = _PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        ok = _k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out.append((e.th32ProcessID, e.th32ParentProcessID, e.szExeFile))
            ok = _k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        _k32.CloseHandle(snap)
    return out


def _cmdline(handle) -> str | None:
    size = 4096
    for _ in range(3):
        buf = ctypes.create_string_buffer(size)
        need = ctypes.c_ulong(0)
        status = _ntdll.NtQueryInformationProcess(handle, _CMDLINE_INFO, buf, size, ctypes.byref(need))
        if status >= 0:
            us = _UNICODE_STRING.from_buffer(buf)
            return ctypes.wstring_at(us.Buffer, us.Length // 2) if us.Buffer else ""
        if need.value <= size:
            return None
        size = need.value  # 缓冲区不够大：按系统给的大小再来一次
    return None


def _details(pid: int, ppid: int, name: str) -> Proc:
    p = Proc(pid, ppid, name)
    h = _k32.OpenProcess(_QUERY_LIMITED, False, pid)
    if not h:
        return p
    try:
        n = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(n.value)
        if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            p.exe = buf.value
        p.cmdline = _cmdline(h)
        times = [wintypes.FILETIME() for _ in range(4)]
        if _k32.GetProcessTimes(h, *(ctypes.byref(t) for t in times)):
            c = times[0]
            p.started = ((c.dwHighDateTime << 32) | c.dwLowDateTime) / 1e7 - 11644473600
    finally:
        _k32.CloseHandle(h)
    return p


def processes(name: str = GAME_EXE) -> list[Proc]:
    """正在运行的、程序名是 name 的进程。"""
    if not IS_WIN:
        return []
    name = name.lower()
    return [_details(pid, ppid, exe) for pid, ppid, exe in _snapshot() if exe.lower() == name]


def process(pid: int) -> Proc | None:
    if not IS_WIN or not pid:
        return None
    for p_pid, ppid, exe in _snapshot():
        if p_pid == pid:
            return _details(p_pid, ppid, exe)
    return None


# ---------------------------------------------------------------- 游戏目录与配置文件

def game_root(exe: str | None) -> str | None:
    """dota2.exe 所在的 Dota 2 根目录（'dota 2 beta'，下面有 game/dota）。"""
    if not exe:
        return None
    d = os.path.dirname(os.path.abspath(exe))
    for _ in range(5):
        if os.path.isdir(os.path.join(d, "game", "dota")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def same_dir(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def cfg_info(root: str, expected: str) -> dict:
    """root 这个 Dota 2 目录里助手的 GSI 配置：在不在、修改时间、内容是不是当前的（端口和令牌一致）。"""
    path = os.path.join(paths.game_paths(root)["gsi_dir"], gsi.CFG_NAME)
    try:
        mtime = os.path.getmtime(path)
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return {"path": path, "exists": False, "mtime": None, "current": False}
    return {"path": path, "exists": True, "mtime": mtime, "current": text == expected}


def steam_configs(procs: list[Proc], lookup=process) -> list[str]:
    """启动了 Dota 2 的那个 Steam 的设置文件。装了两个 Steam（比如国际版和国服）时，注册表里那个不一定是它。"""
    if not procs:
        return []
    newest = max(procs, key=lambda p: p.started or 0)
    parent = lookup(newest.ppid)
    if not parent or not parent.exe:
        return []
    steam = os.path.dirname(parent.exe)
    return sorted(glob.glob(os.path.join(steam, "userdata", "*", "config", "localconfig.vdf")))


# ---------------------------------------------------------------- 诊断

def diagnose(procs: list[Proc], launch: list[dict], helper_root: str | None, cfg_of, now: float) -> dict:
    """返回 {"state", "notes", "install_to", "game_root"}。
    procs：正在运行的 dota2.exe；launch：gsi.launch_options() 的结果；helper_root：助手写入配置的 Dota 2 目录；
    cfg_of(root)：返回 cfg_info(root, ...)；install_to 不为空时，说明应该把配置写进这个目录（正在运行的游戏装在别处）。"""
    flag = gsi.LAUNCH_FLAG
    result = {"state": "", "notes": [], "install_to": None, "game_root": None}
    if not procs:
        result["state"] = "no_game"
        result["notes"] = [HEAD + "Dota 2 还没打开，从 Steam 启动游戏后会自动连上。"] + gsi.launch_hints(launch)
        return result
    p = max(procs, key=lambda x: x.started or 0)
    root = game_root(p.exe)
    result["game_root"] = root
    if p.cmdline is None:
        result["state"] = "unknown"
        result["notes"] = ([HEAD + f"Dota 2 正在运行，但读不到它的启动参数，没法确认有没有带上 {flag}。"]
                           + gsi.launch_hints(launch)
                           + ["改了启动选项，或者助手第一次写入 GSI 配置以后，都要完全退出 Dota 2，再从 Steam 启动。"])
        return result

    chk = gsi.check_flag(p.cmdline)
    if not chk["ok"]:
        result["state"] = "no_flag"
        if chk["problem"] != "missing":
            result["notes"] = [HEAD + gsi.flag_hint(chk, "正在运行的 Dota 2 的启动参数"),
                               "改好以后完全退出 Dota 2，再从 Steam 启动。"]
        elif any(x.get("has_flag") for x in launch):
            result["notes"] = [HEAD + f"Steam 设置里已经有 {flag}，但正在运行的 Dota 2 没带上它。",
                               "可能是改设置之前就开着游戏，或者是直接双击 dota2.exe、用别的启动器打开的，"
                               "也可能加在了另一个 Steam 账号上。完全退出 Dota 2，再从 Steam 库里启动。"]
        else:
            result["notes"] = ([HEAD + f"正在运行的 Dota 2 没带 {flag} 启动。",
                                f"Steam 库 → 右键 Dota 2 →「属性」→「启动选项」里加上 {flag}，"
                                "然后完全退出 Dota 2，再从 Steam 启动。"]
                               + gsi.launch_hints(launch, generic=False))
        return result

    target = root or helper_root
    info = cfg_of(target) if target else None
    if root and helper_root and not same_dir(root, helper_root) and not (info and info["current"]):
        result.update(state="other_install", install_to=root)
        result["notes"] = [HEAD + f"正在运行的 Dota 2 装在「{root}」，助手的 GSI 配置写在「{helper_root}」，"
                                  "不是同一个游戏目录。"]
        return result
    if info is not None and not info["current"]:
        result.update(state="cfg_missing", install_to=target)
        result["notes"] = [HEAD + "游戏目录里的 GSI 配置不见了，或者不是这个助手写的。"]
        return result
    if info and info["mtime"] and p.started and info["mtime"] > p.started + 1:
        result["state"] = "restart"
        result["notes"] = [HEAD + "Dota 2 是在写入 GSI 配置之前打开的，游戏只在启动时读配置：重启一次 Dota 2 就能连上。"]
        return result
    if p.started and now - p.started < STARTUP_GRACE:
        result["state"] = "starting"
        result["notes"] = [HEAD + "Dota 2 正在启动，进到主菜单后就会连上。"]
        return result
    result["state"] = "blocked"
    result["notes"] = [HEAD + f"Dota 2 带着 {flag} 启动了，GSI 配置也在，但数据没有发过来。",
                       "常见原因是安全软件或加速器拦截了本机连接：把助手加进白名单，"
                       "或者在加速器里排除 127.0.0.1，然后重启 Dota 2。"]
    return result
