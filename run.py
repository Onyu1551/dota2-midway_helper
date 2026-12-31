"""迷乱奇境实时出装助手 —— 启动入口。

用法：
  python run.py                 启动助手：屏幕边上出现悬浮图标，点它展开建议
  python run.py --no-float      不用悬浮图标，改为打开网页小窗
  python run.py --check         只做自检（数据、GSI 配置、启动选项）
  python run.py --update-tujian 立即重新下载图鉴数据（英雄商店池 / 强化；平时自带内置图鉴，启动后在后台自动更新）
  python run.py --update-stats  立即检查并热更新选取率参考数据（平时启动后在后台每 24 小时自动检查一次）
  python run.py --rebuild       强制重新从游戏文件提取物品数据
  python run.py --lan           允许同一局域网的手机/平板打开详情页

平时没有命令行窗口：免安装版是无控制台程序，启动助手.bat 用 pythonw 启动；输出都写进 logs/helper.log，
点悬浮面板上的「退出」关闭助手。在终端里带 --check 等参数运行时，结果照常显示在终端里。
"""
from __future__ import annotations

import argparse
import signal
import socket
import sys
import threading
import time
import traceback

from midway import (__version__, advisor, config, console, diagnose, gamedata, gsi, metastats, overlay, paths, runlog,
                    server, shopwatch, shuffle, tujian)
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


def run_floater(app: server.App, url: str, cfg: dict) -> bool:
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
        # 选纪念品时读屏确认没有「新」感叹号的纪念品，记进「收集所有纪念品」的成就记录
        app.shop_watch.souvenir_sink = app.note_souvenirs
    if overlay.IS_WIN:
        # 神秘洗牌纯视觉追踪：亮牌期识别 24 格奖励并追踪 7 轮洗牌，结束后弹出独立置顶 4×6 迷你棋盘
        app.shuffle_watch = shuffle.ShuffleWatcher(log=print)
    try:
        fl = floater.Floater(app, open_details=lambda: overlay.open_window(url), cfg=cfg, save_cfg=config.save)
    except tkinter.TclError as e:
        print(f"[提示] 无法创建悬浮图标（{e}），改用网页小窗。")
        app.shop_watch = None
        app.shuffle_watch = None
        return False
    if app.shop_watch is not None:
        app.shop_watch.start()
        print("商店画框已打开：打开游戏商店时，关注的物品画金框，它们还缺的配件画青框（详情页的设置里可以关）。")
    if app.shuffle_watch is not None:
        app.shuffle_watch.start()
        print("神秘洗牌追踪已就绪：进入洗牌亮牌自动追踪（详情页设置里可关），也可按快捷键或点面板「洗牌追踪」手动启动。")
    signal.signal(signal.SIGINT, lambda *_: fl.request_stop())
    print("悬浮图标已显示在屏幕右侧：点一下展开建议，拖动可以换位置，面板上的「退出」关闭助手。")
    if fl.hk:
        ok = [f"{k['keys']} {k['label']}" for k in fl.hk.status.values() if k["ok"]]
        if ok:
            print("快捷键（游戏里也能用）：" + "；".join(ok))
    hide_console()
    fl.run()
    return True


def hide_console() -> str:
    """悬浮图标出来后处理命令行窗口：只隐藏专门给本进程开的窗口，用户自己打开的终端不动。"""
    state = console.hide()
    if state == "hidden":
        print("命令行窗口已隐藏（不在任务栏里，游戏里也不会弹出来）。点面板上的「退出」关闭助手。")
    elif state == "shared":
        print("在你自己打开的终端里运行：不隐藏这个窗口。关掉它或按 Ctrl+C 也会关闭助手。")
    return state


ERRORS: list[str] = []  # 启动失败的原因，没有终端可显示时用对话框告诉用户


def fail(msg: str) -> int:
    print(f"[错误] {msg}")
    ERRORS.append(msg)
    return 1


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="迷乱奇境实时出装助手")
    ap.add_argument("--port", type=int, help=f"本地端口（默认 {config.DEFAULT_PORT}）")
    ap.add_argument("--lan", action="store_true", help="允许局域网设备访问详情页")
    ap.add_argument("--no-float", action="store_true", help="不显示悬浮图标，改为打开网页小窗")
    ap.add_argument("--no-browser", action="store_true", help="配合 --no-float：不自动打开网页小窗")
    # 旧版 启动助手.bat 和快捷方式会带这个参数，保留着不报错。现在专门给助手开的命令行窗口总会自动隐藏
    ap.add_argument("--minimize-console", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--rebuild", action="store_true", help="强制重新提取游戏物品数据")
    ap.add_argument("--update-tujian", action="store_true", help="重新下载图鉴数据")
    ap.add_argument("--update-stats", action="store_true", help="立即检查并热更新选取率参考数据")
    ap.add_argument("--check", action="store_true", help="只做自检后退出")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None, headless: bool = False, log_path: str | None = None) -> int:
    """headless：没有终端可显示输出（双击无控制台的 exe、pythonw 启动），输出只进 logs/helper.log。"""
    args = parse_args(argv)
    print(f"== 迷乱奇境实时出装助手 v{__version__} ==")
    if log_path:
        print(f"运行日志：{log_path}（出问题时把它发给作者）")
    cfg = config.ensure(args.port)
    dota = paths.dota_dir()
    print(f"Dota 2 目录：{dota or '未找到（可设置环境变量 DOTA_DIR）'}")

    try:
        data = gamedata.load_or_build(force=args.rebuild)
    except FileNotFoundError as e:
        return fail(str(e))
    if args.update_tujian:
        try:
            tj = tujian.update()
        except tujian.TujianError as e:
            print(f"[警告] {e}，继续使用本地或内置的图鉴")
            tj = tujian.load(log=print)
    else:
        # 不联网：用本地下载的 / 内置兜底里较新的一份，启动零等待；最新图鉴由下面的 tj_updater 在后台下载
        tj = tujian.load(log=print)
    meta = metastats.load(log=print)  # 选取率参考：热更新缓存和内置版里较新的一份；读不到时不显示选取率，不影响其他功能
    cat = advisor.Catalog(data, tj, meta)
    # 每天热更新选取率参考（GitHub data 分支，jsDelivr 优先）：后台线程里检查，断网不影响使用
    stats_updater = metastats.Updater(current=lambda: cat.meta, apply=cat.set_meta, log=print)
    # 图鉴后台更新（miluantujian.com）：没有 data/tujian.json 或满 24 小时才下载，失败静默重试，成功后热替换
    tj_updater = tujian.Updater(current=lambda: cat.tujian, apply=cat.set_tujian, log=print)
    if args.update_stats:
        print("正在检查选取率参考数据更新…")
        stats_updater.check(force=True)  # 结果（已热更新 / 已是最新 / 连不上）会记一行
    src = "游戏文件" if cat.pool_source == "game" else (f"图鉴 {tujian.describe(tj)}" if tj else "无")
    print(f"物品 {len(data['items'])} 件；英雄商店池 {len(cat.heroes)} 名英雄（{src}）；" +
          (f"技能强化数值：图鉴 {tujian.describe(tj)}" if tj else
           f"无图鉴数据，强化建议不可用（{tujian.update_hint()}）"))
    info = cat.meta.info()
    if info:
        st, cm = info["steam"], info["community"]
        origin = "每日热更新" if info["origin"] == "cache" else "随程序内置"
        print(f"选取率参考（{info['date']}，{origin}）：全服 {st['matches']:,} 局 / {st['players']:,} 人次（{st['to']}），"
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
        if headless:  # 双击带 --check 的快捷方式：没有终端，告诉用户结果在哪
            console.message_box(f"自检完成，结果写在运行日志里：\n{log_path or paths.LOG_DIR}", error=False)
        return 0

    prog = Progress(paths.PROGRESS_JSON, data.get("achievements"), data["items"], name_of=cat.cn,
                    pools=data.get("pools"), hero_name_of=cat.hero_display)
    s = prog.summary()
    print(f"成就记录：已完成 {s['done_count']}/{s['total']}，古董已打造 {s['antiques']['count']}/{s['antiques']['target']}，"
          f"纪念品已收集 {s['souvenirs']['count']}/{s['souvenirs']['total']}，"
          f"木偶王+ 已通关英雄 {s['heroes']['count']}/{s['heroes']['total']}")
    app = server.App(cat, cfg["token"], meta={
        "app_version": __version__,
        "client_version": data.get("game", {}).get("client_version"),
        "gamedata_built": data.get("built_at"),
        "tujian_built": tj.get("built") if tj else None,
        "tujian_origin": tj.get("origin") if tj else None,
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
    app.icons = IconStore(dota, data["items"], data.get("game", {}).get("client_version", ""), heroes=data.get("heroes"))
    # 从这里起热更新要通过 App 换数据：建议缓存失效，并立即推给悬浮窗和详情页
    stats_updater.apply = app.reload_meta
    app.stats_updater = stats_updater
    tj_updater.apply = app.reload_tujian
    app.tujian_updater = tj_updater
    host = "0.0.0.0" if args.lan else "127.0.0.1"
    url = f"http://127.0.0.1:{cfg['port']}/"
    try:
        httpd, stop = server.serve(app, host, cfg["port"])
    except OSError as e:
        return fail(f"端口 {cfg['port']} 无法使用（{e}）。可能助手已经在运行了。")
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True).start()
    threading.Thread(target=app.run_diagnosis, kwargs={"force": True}, daemon=True).start()
    # 选取率参考热更新：满 24 小时才联网检查（刚用 --update-stats 成功检查过的不会重复），之后每小时看一次是否又满 24 小时
    stats_updater.start(stop)
    tj_updater.start(stop)  # 图鉴：不阻塞启动，下载成功后热替换，失败隔一会儿静默重试
    print(f"详情页地址：{url}")
    if args.lan:
        ip = lan_ip()
        if ip:
            print(f"手机/平板访问：http://{ip}:{cfg['port']}/ （需在同一局域网，Windows 防火墙可能会询问）")
    print("进入迷乱奇境后会自动刷新。")

    try:
        if args.no_float or not run_floater(app, url, cfg):
            web_window(url, args.no_browser, headless)
    except KeyboardInterrupt:
        pass
    finally:
        # 面板上的「退出」、Ctrl+C、关掉对话框都走到这里：停掉 HTTP 服务和后台刷新，其余后台线程都是 daemon，随进程结束
        stop.set()
        httpd.shutdown()
        httpd.server_close()
        print("已退出。")
    return 0


def web_window(url: str, no_browser: bool, headless: bool) -> None:
    """不用悬浮图标时：打开网页小窗，阻塞到用户要求退出。
    没有命令行窗口时没法按 Ctrl+C，改为显示一个对话框，点「确定」就关闭助手，不会留下看不见、关不掉的进程。"""
    how = None if no_browser else overlay.open_window(url)
    if how:
        print(f"已用 {how} 打开网页小窗。")
    if headless:
        head = f"已改用网页小窗：\n{url}" if how else f"详情页地址：\n{url}"
        console.message_box(f"悬浮图标没有显示（加了 --no-float，或者 Tk 用不了，原因见运行日志），{head}\n\n"
                            "助手正在运行，点「确定」关闭助手。", error=False)
        return
    print("按 Ctrl+C 退出。")
    while True:
        time.sleep(1)


def prepare_output(argv: list[str]) -> tuple[bool, str | None]:
    """启动时先安排好输出去哪，返回 (headless, 日志路径)。
    无控制台运行（双击 exe、pythonw）时 stdout / stderr 是 None：带 --check 等参数从终端运行的，挂到那个终端上显示；
    其余情况只写日志（headless）。"""
    if console.no_output() and console.wants_terminal(argv):
        console.attach_parent()
    headless = console.no_output()
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(errors="replace", line_buffering=True)
        except (OSError, ValueError):
            pass
    log_path = runlog.start()  # 之后显示的内容（含报错）同时写进 logs/helper.log
    console.fill_streams()  # 日志也打不开时，剩下的 None 换成丢弃输出的对象，print 和报错输出都不会出错
    return headless, log_path


def failure_text(code: int, log_path: str | None) -> str:
    reason = "\n".join(ERRORS[-3:]) or f"启动失败（退出码 {code}）。"
    where = log_path or paths.LOG_DIR
    return f"迷乱奇境助手没能启动：\n\n{reason}\n\n详细信息见运行日志：\n{where}\n出了问题想反馈时，把这个文件发给作者。"


def entry(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    headless, log_path = prepare_output(argv)
    try:
        code = main(argv, headless, log_path)
    except SystemExit as e:  # argparse：--help 正常退出，参数写错时退出码 2（错误说明已经写进日志）
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        if code:
            ERRORS.append("命令行参数写错了：" + " ".join(argv))
    except Exception as e:  # noqa: BLE001
        if not (paths.FROZEN or headless):
            raise  # 源码在终端里运行：照常显示完整报错
        traceback.print_exc()  # 写进日志
        ERRORS.append(f"启动时出错：{e!r}")
        code = 1
    if code:
        if headless:
            console.message_box(failure_text(code, log_path))  # 没有窗口可显示：不会一声不响地退出
        elif console.own_console() and not console.hidden:
            try:
                input("按回车键关闭窗口…")  # 专门给助手开的窗口（双击 run.py）出错时，不会一闪而过
            except (EOFError, OSError, RuntimeError):
                pass
    return code


if __name__ == "__main__":
    sys.exit(entry())
