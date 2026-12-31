"""把助手打包成不用装 Python 的 Windows 免安装版（PyInstaller，文件夹模式）。

用法：python build_exe.py            版本号取 midway/__init__.py 里的 __version__
      python build_exe.py 1.0.1      写了版本号时必须和 __version__ 一致，免得压缩包名和程序里显示的对不上
输出：
  dist/MidwayHelper/                          程序文件夹，双击里面的 MidwayHelper.exe
  dist/MidwayHelper-v1.0.1-windows-x64.zip    发布用的压缩包，上传到 GitHub Release
打包工具装在 build/venv 里，不影响本机的 Python；助手运行时仍然只用标准库。
国内下载 PyInstaller 慢的话，先设置镜像：set PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import venv
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
BUILD = os.path.join(ROOT, "build")
VENV = os.path.join(BUILD, "venv")
DIST = os.path.join(ROOT, "dist")
NAME = "MidwayHelper"
PYINSTALLER = "pyinstaller>=6.10,<7"
# 用户在程序文件夹里运行过以后会生成这些，压缩包里不能带（有令牌、Steam 账号等）
PRIVATE = ("data", "logs")
META_STATS = os.path.join(ROOT, "midway", "meta_stats.json")
TUJIAN_FALLBACK = os.path.join(ROOT, "midway", "tujian_fallback.json")

GUIDE = """迷乱奇境实时出装助手 {version}（免安装版）

1. 先把压缩包完整解压（不要只拿出 exe），再双击 MidwayHelper.exe。
2. Windows 可能提示「Windows 已保护你的电脑」：点「更多信息」→「仍要运行」。
   这个程序没有数字签名，所以会这样提示。
3. Steam 库 → 右键 Dota 2 →「属性」→「启动选项」，在已有内容后面加上 -gamestateintegration。
4. Dota 2 设置 → 视频 → 显示模式 选「无边框窗口」或「窗口化」都可以（只有独占全屏会挡住悬浮窗）。
5. 第一次启动会从本机游戏文件提取数据，并在 Dota 2 目录里写入 GSI 配置文件。
   之后重启一次 Dota 2，进入迷乱奇境，屏幕边上的圆标就会自动刷新。

助手没有命令行窗口（不会在游戏里弹出黑框，任务栏里也没有它），屏幕边上的圆标就是它。
关闭助手：点圆标展开面板，点面板上的「退出」。启动失败时会弹出对话框说明原因。
想看自检结果：在本文件夹的地址栏输入 cmd 回车，再运行 MidwayHelper.exe --check，结果显示在这个命令行窗口里
（会接在提示符后面显示，显示完按一下回车）。同样的内容也写在 logs\\helper.log 里。

开局挑装备：识别到英雄后，面板顶部有仿 Dota 2 商店的「商店选装」图标墙（专属古董 / 常规成品，按通关局选取率排序），
左键点图标加入或取消关注，金框 ★ 是已关注的；关注了东西以后它收成一行，点那一行可以随时展开 / 收起。
抄高手作业：「商店选装」下面有一行「▸ 高难路线（难6+）」，点开是社区玩家难度 6+ 优先的通关装备，
点「全收藏」把整套加进关注（游戏商店里跟着画金框）；详情页的「高难通关路线」还能「仅看这套」。
快捷键：Ctrl+Alt+F8 神秘洗牌追踪 / 棋盘，Ctrl+Alt+F9 展开/收起面板，Ctrl+Alt+F10 隐藏/显示，Ctrl+Alt+F11 鼠标穿透。
神秘洗牌（奖励关 4×6 猜箱子）：进入 6 秒亮牌画面时助手会自动识别红心 / 属性书 / 500 / 150 并追踪 7 轮洗牌，
结束后弹出独立置顶的 4×6 迷你棋盘（支持「只看重点」高亮红心+属性书、点击标记已开箱），也可按 Ctrl+Alt+F8 或点面板底部的「洗牌追踪」手动启动；
不想要自动检测的话可在详情页「悬浮窗设置」里取消勾选「神秘洗牌自动追踪」。
觉得悬浮窗的字小或面板太大：在详情页「悬浮窗设置」里拖「悬浮窗大小」滑块（80%~150%），
或者在游戏里按住 Ctrl 在面板 / 圆标上滚动滚轮，圆标、面板、文字和图标一起缩放，立即生效。
也可以直接点面板上「详情」右边的「调整」，在面板里调大小（80%~150%）和透明度（40%~100%）；
透明度只作用于面板、数值卡片和圆标，商店里的框和选取率角标始终不透明。
游戏里选纪念品时（比如门奖「选择你的免费纪念品！」），每个候选纪念品上方会标出难度 5+ 选取率，最高的标 ★，
不用关注装备；不想要的话在详情页「悬浮窗设置」里取消勾选「选纪念品时在游戏内显示难 5+ 选取率」。
打开游戏商店买装备时，主商品和右边限时特惠装备上方会标出本英雄通关局选取率（如「通关 41%」），
这一屏最高且不低于 10% 的标 ★；同样不用关注装备，不想要的话取消勾选「买装备时在商店里显示选取率」。
需要先在游戏里进入过一次迷乱奇境（活动文件要先下载到本机）。

选取率每天自动更新：助手启动后在后台检查线上数据（每 24 小时一次，断网不影响使用），有新的就存到 data\\meta_stats.json
并立即生效，不用重启；详情页底部「更新选取率」按钮可以马上检查一次，也可以运行 MidwayHelper.exe --update-stats。
下载的数据坏了或比程序自带的旧时，自动用程序自带的那份。

技能强化数值和英雄池来自迷乱奇境图鉴（https://miluantujian.com/，玩家整理，以游戏内为准）。程序里自带一份图鉴，
第一次启动、断网或连不上图鉴网站时也能直接用，不用等；助手启动后在后台下载最新图鉴存到 data\\tujian.json
（每 24 小时一次，失败会自动重试），下载好立即生效，不用重启。想马上更新：点详情页底部的「更新图鉴」按钮，
旁边写着当前图鉴的日期和来源（内置兜底 / 已同步）；也可以运行 MidwayHelper.exe --update-tujian。

一直灰圈、或者一直提示没加启动选项：先看悬浮面板顶部的提示，助手会检查正在运行的游戏，
告诉你具体原因（比如启动选项拼错了、用了全角符号、改完没重启游戏）。
启动选项要一字不差地写 -gamestateintegration（英文半角）；进游戏后圆标变绿就说明没问题。

出了问题想反馈：把本文件夹 logs\\ 里的 helper.log（运行日志，启动信息、连接诊断和报错都在里面）
和 gsi_events.log 发给作者。这两个文件里没有令牌，Steam 账号只显示后 4 位；
同一个文件夹里的 last_gsi.json、last_gsi_ingame.json 有你的 SteamID 和游戏昵称，不要公开贴出来。

数据和设置保存在本文件夹的 data\\ 里，里面有 GSI 令牌和成就记录，不要发给别人。
升级到新版本时，把旧版文件夹里的 data 文件夹复制到新版文件夹里，关注列表、成就记录和设置都会保留；
不复制也能用，只是要再重启一次 Dota 2。
完整说明见项目 GitHub 页面上的 README。
"""


def venv_python() -> str:
    py = os.path.join(VENV, "Scripts", "python.exe")
    if not os.path.isfile(py):
        print("创建打包用的虚拟环境 build/venv …")
        venv.create(VENV, with_pip=True)
    print(f"安装 {PYINSTALLER} …")
    subprocess.check_call([py, "-m", "pip", "install", "--disable-pip-version-check", "-q", PYINSTALLER])
    return py


def build(py: str) -> str:
    if not os.path.isfile(META_STATS):
        raise SystemExit(f"缺少 {META_STATS}（选取率参考数据），先运行 tools/build_meta_stats.py 生成。")
    if not os.path.isfile(TUJIAN_FALLBACK):
        raise SystemExit(f"缺少 {TUJIAN_FALLBACK}（内置兜底图鉴），先运行 tools/update_tujian_fallback.py 生成。")
    print("打包中（约一分钟）…")
    subprocess.check_call([
        py, "-m", "PyInstaller", "--noconfirm", "--clean", "--name", NAME,
        # 无控制台程序：双击时根本不创建命令行窗口，游戏里不会弹出黑框，也不占任务栏和 Alt+Tab。
        # 输出写进 logs/helper.log；从终端带 --check 等参数运行时挂到那个终端上显示（midway/console.py）
        "--noconsole",
        "--add-data", f"{os.path.join(ROOT, 'web')}{os.pathsep}web",
        # 选取率参考数据（paths.META_STATS_JSON 在打包资源的 midway/ 下面找它）
        "--add-data", f"{META_STATS}{os.pathsep}midway",
        # 内置兜底图鉴（paths.TUJIAN_FALLBACK_JSON）：第一次启动连不上 miluantujian.com 也有强化建议
        "--add-data", f"{TUJIAN_FALLBACK}{os.pathsep}midway",
        "--hidden-import", "midway.floater",  # 悬浮窗是在函数里按需导入的
        "--distpath", DIST, "--workpath", os.path.join(BUILD, "pyinstaller"), "--specpath", BUILD,
        os.path.join(ROOT, "run.py"),
    ], cwd=ROOT)
    return os.path.join(DIST, NAME)


def package(app: str, version: str) -> str:
    with open(os.path.join(app, "使用说明.txt"), "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write(GUIDE.format(version=version))
    shutil.copyfile(os.path.join(ROOT, "README.md"), os.path.join(app, "README.md"))
    zpath = os.path.join(DIST, f"{NAME}-{version}-windows-x64.zip")
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for dp, dn, fn in os.walk(app):
            if os.path.normpath(dp) == os.path.normpath(app):
                dn[:] = [d for d in dn if d not in PRIVATE]
            for name in fn:
                full = os.path.join(dp, name)
                z.write(full, os.path.join(NAME, os.path.relpath(full, app)))
    return zpath


def main() -> int:
    if sys.platform != "win32":
        print("只能在 Windows 上打包。")
        return 1
    sys.path.insert(0, ROOT)
    from midway import __version__

    want = sys.argv[1].lstrip("v") if len(sys.argv) > 1 else __version__
    if want != __version__:
        print(f"版本号对不上：命令里写的是 {want}，midway/__init__.py 里是 {__version__}。先改 __version__ 再打包。")
        return 1
    version = "v" + __version__
    app = build(venv_python())
    zpath = package(app, version)
    size = os.path.getsize(zpath) / 1024 / 1024
    print(f"\n完成：\n  程序文件夹 {app}\n  发布压缩包 {zpath}（{size:.1f} MB）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
