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

from midway import (__version__, advisor, config, diagnose, gamedata, gsi, metastats, overlay, paths, runlog, server,
                    shopwatch, tujian)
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
    if overlay.IS_WIN and app.icons is not None:
        # 商店读屏：在游戏商店里给关注的物品和缺的配件画框（只截屏认图标，不读游戏内存）
        app.shop_watch = shopwatch.ShopWatcher(app.cat, app.icons, log=print)
    try:
        fl = floater.Floater(app, open_details=lambda: overlay.open_window(url), cfg=cfg, save_cfg=config.save)
    except tkinter.TclError as e:
        print(f"[提示] 无法创建悬浮图标（{e}），改用网页小窗。")
        app.shop_watch = None
        return False
    if app.shop_watch is not None:
        app.shop_watch.start()
        print("商店画框已打开：打开游戏商店时，关注的物品画金框，它们还缺的配件画青框（详情页的设置里可以关）。")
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

    log_path = runlog.start()  # 之后命令行里显示的内容（含报错）同时写进 logs/helper.log
    print(f"== 迷乱奇境实时出装助手 v{__version__} ==")
    if log_path:
        print(f"运行日志：{log_path}（出问题时把它发给作者）")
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
    meta = metastats.load(log=print)  # 内置的选取率参考数据；读不到时不显示选取率，不影响其他功能
    cat = advisor.Catalog(data, tj, meta)
    src = "游戏文件" if cat.pool_source == "game" else (f"图鉴 {tj.get('built')}" if tj else "无")
    print(f"物品 {len(data['items'])} 件；英雄商店池 {len(cat.heroes)} 名英雄（{src}）；" +
          (f"技能强化数值：图鉴 {tj.get('built')}" if tj else "无图鉴数据，强化建议不可用"))
    info = meta.info()
    if info:
        st, cm = info["steam"], info["community"]
        print(f"选取率参考：全服 {st['matches']:,} 局 / {st['players']:,} 人次（{st['to']}），"
              f"社区难度 {cm['min_difficulty']}+ 胜利构筑 {cm['builds']:,} 条")

    if dota:
        path, changed = gsi.install_cfg(cfg["port"], cfg["token"], dota)
        print(("已写入" if changed else "已存在") + f" GSI 配置：{path}")
        if changed:
            print("  → 如果 Dota 2 正开着，需要重启游戏后配置才会生效。")
    running = diagnose.processes()  # 正在运行的 Dota 2（Windows 以外返回空）
    launch = gsi.launch_options(diagnose.steam_configs(running))
    if launch:
        for x in launch:
            print(f"Steam 账号 {gsi.account_label(x['account'])} 的 Dota 2 启动选项：{x['options'] or '（空）'}")
        hints = gsi.launch_hints(launch)
        if hints:
            print("[需要你操作] " + hints[0])
            for h in hints[1:]:
                print("  " + h)
    if running:
        # 游戏开着时，它实际带的启动参数比 Steam 设置文件准
        newest = max(running, key=lambda p: p.started or 0)
        if newest.cmdline is None:
            print("Dota 2 正在运行，但读不到它的启动参数。")
        else:
            chk = gsi.check_flag(newest.cmdline)
            print(f"Dota 2 正在运行，启动参数里有 {gsi.LAUNCH_FLAG}。" if chk["ok"] else
                  "[需要你操作] " + gsi.flag_hint(chk, "正在运行的 Dota 2 的启动参数") + "改好后重启 Dota 2。")
    display = overlay.display_mode()  # 游戏开着时看游戏窗口，没开时读 video.txt
    if display:
        note = overlay.display_note(display)
        print(f"[提示] {note}" if note else
              f"Dota 2 显示模式：{overlay.DISPLAY_NAMES.get(display, display)}（无边框窗口和窗口化都支持）。")
    if args.check:
        return 0

    prog = Progress(paths.PROGRESS_JSON, data.get("achievements"), data["items"], name_of=cat.cn)
    s = prog.summary()
    print(f"成就记录：已完成 {s['done_count']}/{s['total']}，古董已打造 {s['antiques']['count']}/{s['antiques']['target']}")
    app = server.App(cat, cfg["token"], meta={
        "app_version": __version__,
        "client_version": data.get("game", {}).get("client_version"),
        "gamedata_built": data.get("built_at"),
        "tujian_built": tj.get("built") if tj else None,
    }, progress=prog, watchlist=Watchlist(paths.WATCHLIST_JSON), cfg=cfg, save_cfg=config.save)
    app.launch = launch
    app.display_mode = display
    app.display_detect = overlay.display_mode
    app.allow_lan = args.lan
    # 收不到游戏数据时自动查原因（看正在运行的 Dota 2），游戏装在别处时把 GSI 配置也写过去
    app.dota_dir = dota
    app.gsi_port = cfg["port"]
    app.diag_enabled = diagnose.IS_WIN and bool(dota)
    app.auto_fix_cfg = True
    app.icons = IconStore(dota, data["items"], data.get("game", {}).get("client_version", ""))
    host = "0.0.0.0" if args.lan else "127.0.0.1"
    url = f"http://127.0.0.1:{cfg['port']}/"
    try:
        httpd, stop = server.serve(app, host, cfg["port"])
    except OSError as e:
        print(f"[错误] 端口 {cfg['port']} 无法使用（{e}）。可能助手已经在运行了。")
        return 1
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True).start()
    threading.Thread(target=app.run_diagnosis, kwargs={"force": True}, daemon=True).start()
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
