"""定位 Steam / Dota 2 安装目录及本项目的数据目录。"""
from __future__ import annotations

import glob
import os
import sys

from . import kv

def _locate(frozen: bool, executable: str, bundle: str | None, here: str) -> tuple[str, str]:
    """返回 (放 data/ 和 logs/ 的目录, 放 web/ 的目录)。
    源码运行时两者都是项目目录；打包成 exe（PyInstaller）后，数据放在 exe 所在的文件夹，网页文件在打包资源里。"""
    if frozen:
        app = os.path.dirname(os.path.abspath(executable))
        return app, bundle or app
    project = os.path.dirname(os.path.dirname(os.path.abspath(here)))
    return project, project


FROZEN = bool(getattr(sys, "frozen", False))
PROJECT_DIR, RESOURCE_DIR = _locate(FROZEN, sys.executable, getattr(sys, "_MEIPASS", None), __file__)
DATA_DIR = os.path.join(PROJECT_DIR, "data")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
LOG_DIR = os.path.join(PROJECT_DIR, "logs")
WEB_DIR = os.path.join(RESOURCE_DIR, "web")
GAMEDATA_JSON = os.path.join(DATA_DIR, "gamedata.json")
TUJIAN_JSON = os.path.join(DATA_DIR, "tujian.json")
# 随程序发布的图鉴兜底（迷乱奇境图鉴 miluantujian.com 的精简数据）：data/tujian.json 没有或坏了时用，
# 打包时 build_exe.py 用 --add-data 带上
TUJIAN_FALLBACK_JSON = os.path.join(RESOURCE_DIR, "midway", "tujian_fallback.json")
CONFIG_JSON = os.path.join(DATA_DIR, "config.json")
PROGRESS_JSON = os.path.join(DATA_DIR, "progress.json")
WATCHLIST_JSON = os.path.join(DATA_DIR, "watchlist.json")
# 随程序发布的选取率参考数据：放在 midway/ 包里（打包时 build_exe.py 用 --add-data 带上，不在 data/ 里）
META_STATS_JSON = os.path.join(RESOURCE_DIR, "midway", "meta_stats.json")
# 每天热更新下载的选取率参考数据：放在 data/ 里（源码和免安装版都可写，打包压缩包时 data/ 整个跳过）。
# 读取时和上面的内置版比较，用两者中合法且更新的一份（metastats.load）
META_STATS_CACHE = os.path.join(DATA_DIR, "meta_stats.json")
# 上次成功检查远端数据的时间（24 小时内不重复检查）
META_STATS_STAMP = os.path.join(CACHE_DIR, "meta_stats_check.json")

DOTA_APP_ID = "570"


def steam_dir() -> str | None:
    env = os.environ.get("STEAM_DIR")
    if env and os.path.isdir(env):
        return env
    if sys.platform == "win32":
        try:
            import winreg

            for hive, sub in (
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam"),
            ):
                try:
                    with winreg.OpenKey(hive, sub) as k:
                        for name in ("SteamPath", "InstallPath"):
                            try:
                                p = winreg.QueryValueEx(k, name)[0]
                            except OSError:
                                continue
                            if p and os.path.isdir(p):
                                return os.path.normpath(p)
                except OSError:
                    continue
        except ImportError:
            pass
    for p in (r"C:\Program Files (x86)\Steam", os.path.expanduser("~/.steam/steam")):
        if os.path.isdir(p):
            return p
    return None


def dota_dir() -> str | None:
    """返回 '.../steamapps/common/dota 2 beta'。可用环境变量 DOTA_DIR 覆盖。"""
    env = os.environ.get("DOTA_DIR")
    if env and os.path.isdir(env):
        return env
    s = steam_dir()
    if not s:
        return None
    libs = [s]
    vdf = os.path.join(s, "steamapps", "libraryfolders.vdf")
    if os.path.isfile(vdf):
        try:
            data = kv.load_file(vdf)
            folders = next(iter(data.values()))
            for entry in folders.values():
                if isinstance(entry, dict) and entry.get("path"):
                    apps = entry.get("apps") or {}
                    path = entry["path"]
                    if DOTA_APP_ID in apps:
                        libs.insert(0, path)
                    else:
                        libs.append(path)
        except Exception:
            pass
    for lib in libs:
        cand = os.path.join(lib, "steamapps", "common", "dota 2 beta")
        if os.path.isdir(os.path.join(cand, "game", "dota")):
            return os.path.normpath(cand)
    return None


def game_paths(dota: str) -> dict:
    game = os.path.join(dota, "game")
    return {
        "main_vpk": os.path.join(game, "dota", "pak01_dir.vpk"),
        "addon": os.path.join(game, "dota_addons", "dark_carnival"),
        "gsi_dir": os.path.join(game, "dota", "cfg", "gamestate_integration"),
    }


def steam_localconfigs() -> list[str]:
    s = steam_dir()
    if not s:
        return []
    return glob.glob(os.path.join(s, "userdata", "*", "config", "localconfig.vdf"))
