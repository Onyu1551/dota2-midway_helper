"""迷乱奇境实时出装助手 —— 启动入口。

用法：
  python run.py                 启动助手：屏幕边上出现悬浮图标，点它展开建议
  python run.py --no-float      不用悬浮图标，改为打开网页小窗
  python run.py --check         只做自检（数据、GSI 配置、启动选项）
  python run.py --update-tujian 重新下载图鉴数据（英雄商店池 / 强化）
  python run.py --rebuild       强制重新从游戏文件提取物品数据
  python run.py --lan           允许同一局域网的手机/平板打开详情页
"""
from __future__ import annotations

import argparse
import signal
import socket
import sys
import threading
import time
import traceback

from midway import advisor, config, gamedata, gsi, overlay, paths, server, tujian
from midway.icons import IconStore
from midway.progress import Progress
from midway.watchlist import Watchlist


def lan_ip() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # 不会真的发包，只用于确定本机出口地址
            return s.getsockname()[0]
    except OSError:
        return None


def run_floater(app: server.App, url: str, cfg: dict, minimize_console: bool) -> bool:
    """显示悬浮图标并阻塞到它被关闭。tkinter 不可用时返回 False。"""
    try:
        import tkinter

        from midway import floater
    except ImportError as e:
        print(f"[提示] 当前 Python 没有 tkinter（{e}），改用网页小窗。")
        return False
    try:
        fl = floater.Floater(app, open_details=lambda: overlay.open_window(url), cfg=cfg, save_cfg=config.save)
    except tkinter.TclError as e:
        print(f"[提示] 无法创建悬浮图标（{e}），改用网页小窗。")
        return False
    signal.signal(signal.SIGINT, lambda *_: fl.request_stop())
    print("悬浮图标已显示在屏幕右侧：点一下展开建议，拖动可以换位置，面板上的「退出」关闭助手。")
    if fl.hk:
        ok = [f"{k['keys']} {k['label']}" for k in fl.hk.status.values() if k["ok"]]
        if ok:
            print("快捷键（游戏里也能用）：" + "；".join(ok))
    if minimize_console:
        overlay.minimize_console()
    fl.run()
    return True


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace", line_buffering=True)
    ap = argparse.ArgumentParser(description="迷乱奇境实时出装助手")
    ap.add_argument("--port", type=int, help=f"本地端口（默认 {config.DEFAULT_PORT}）")
    ap.add_argument("--lan", action="store_true", help="允许局域网设备访问详情页")
    ap.add_argument("--no-float", action="store_true", help="不显示悬浮图标，改为打开网页小窗")
    ap.add_argument("--no-browser", action="store_true", help="配合 --no-float：不自动打开网页小窗")
    ap.add_argument("--minimize-console", action="store_true", help="悬浮图标出现后把命令行窗口最小化")
    ap.add_argument("--rebuild", action="store_true", help="强制重新提取游戏物品数据")
    ap.add_argument("--update-tujian", action="store_true", help="重新下载图鉴数据")
    ap.add_argument("--check", action="store_true", help="只做自检后退出")
    args = ap.parse_args()
    if paths.FROZEN and overlay.own_console():
        args.minimize_console = True  # 双击 exe：和 启动助手.bat 一样，悬浮图标出来后把命令行窗口最小化

    print("== 迷乱奇境实时出装助手 ==")
    cfg = config.ensure(args.port)
    dota = paths.dota_dir()
    print(f"Dota 2 目录：{dota or '未找到（可设置环境变量 DOTA_DIR）'}")

    try:
        data = gamedata.load_or_build(force=args.rebuild)
    except FileNotFoundError as e:
        print(f"[错误] {e}")
        return 1
    if args.update_tujian:
        try:
            tj = tujian.update()
        except tujian.TujianError as e:
            print(f"[警告] {e}，继续使用本地缓存")
            tj = tujian.load(auto_fetch=False)
    else:
        tj = tujian.load(auto_fetch=True)
    cat = advisor.Catalog(data, tj)
    src = "游戏文件" if cat.pool_source == "game" else (f"图鉴 {tj.get('built')}" if tj else "无")
    print(f"物品 {len(data['items'])} 件；英雄商店池 {len(cat.heroes)} 名英雄（{src}）；" +
          (f"技能强化数值：图鉴 {tj.get('built')}" if tj else "无图鉴数据，强化建议不可用"))

    if dota:
        path, changed = gsi.install_cfg(cfg["port"], cfg["token"], dota)
        print(("已写入" if changed else "已存在") + f" GSI 配置：{path}")
        if changed:
            print("  → 如果 Dota 2 正开着，需要重启游戏后配置才会生效。")
    launch = gsi.launch_options()
    if launch:
        for x in launch:
            print(f"Steam 账号 {x['account']} 的 Dota 2 启动选项：{x['options'] or '（空）'}")
        if not any(x["has_flag"] for x in launch):
            print(f"[需要你操作] Steam 库 → Dota 2 右键「属性」→「启动选项」里加上 {gsi.LAUNCH_FLAG} ，否则游戏不会推送数据。")
    display = overlay.dota_display_mode()
    if display == "fullscreen":
        print("[提示] Dota 2 是「全屏」显示模式，悬浮图标会被挡住：设置 → 视频 → 显示模式 改成「无边框窗口」。")
    if args.check:
        return 0

    prog = Progress(paths.PROGRESS_JSON, data.get("achievements"), data["items"], name_of=cat.cn)
    s = prog.summary()
    print(f"成就记录：已完成 {s['done_count']}/{s['total']}，古董已打造 {s['antiques']['count']}/{s['antiques']['target']}")
    app = server.App(cat, cfg["token"], meta={
        "client_version": data.get("game", {}).get("client_version"),
        "gamedata_built": data.get("built_at"),
        "tujian_built": tj.get("built") if tj else None,
    }, progress=prog, watchlist=Watchlist(paths.WATCHLIST_JSON), cfg=cfg, save_cfg=config.save)
    app.launch = launch
    app.display_mode = display
    app.allow_lan = args.lan
    app.icons = IconStore(dota, data["items"], data.get("game", {}).get("client_version", ""))
    host = "0.0.0.0" if args.lan else "127.0.0.1"
    url = f"http://127.0.0.1:{cfg['port']}/"
    try:
        httpd, stop = server.serve(app, host, cfg["port"])
    except OSError as e:
        print(f"[错误] 端口 {cfg['port']} 无法使用（{e}）。可能助手已经在运行了。")
        return 1
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True).start()
    print(f"详情页地址：{url}")
    if args.lan:
        ip = lan_ip()
        if ip:
            print(f"手机/平板访问：http://{ip}:{cfg['port']}/ （需在同一局域网，Windows 防火墙可能会询问）")
    print("进入迷乱奇境后会自动刷新。")

    try:
        if args.no_float or not run_floater(app, url, cfg, args.minimize_console):
            if not args.no_browser:
                print(f"已用 {overlay.open_window(url)} 打开网页小窗。按 Ctrl+C 退出。")
            while True:
                time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        httpd.shutdown()
        httpd.server_close()
        print("已退出。")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception:  # noqa: BLE001
        if not paths.FROZEN:
            raise
        traceback.print_exc()
        code = 1
    if code and paths.FROZEN and overlay.own_console():
        input("按回车键关闭窗口…")  # 双击 exe 出错时，窗口不会一闪而过
    sys.exit(code)
