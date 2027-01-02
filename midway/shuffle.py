"""「神秘洗牌」（bonus_mystery_box）纯视觉追踪引擎。

完全基于 Python 3.13 标准库，只通过屏幕像素（与截图相同）追踪 4×6 = 24 个箱子的 7 轮洗牌置换，
不读游戏内存、不改游戏文件，也不引入任何第三方依赖。

规则常数来自游戏脚本 npc_abilities_event_rounds.txt：
  - 固定 4 行 × 6 列 = 24 格，亮牌与洗牌全程固定俯视镜头；
  - 24 格奖励总数严格固定：1 红心（HRT）+ 4 属性书（TOM）+ 12 大金币 500（BIG）+ 7 小金币 150（SML）；
  - 时序：亮牌 6s → 箱子落下 1s → 3 轮慢洗 + 4 轮快洗（共 7 轮，每轮约 10 对 8-邻域两两交换、4 个静止）。

模块分层：
  1. 纯视觉算子（无平台/GUI 依赖，可直接拿离线 RGB24 帧单测）：
     solve_homography / apply_homography / detect_reveal_screen / auto_fit_box_grid /
     classify_reveal / solve_joint
  2. 在线因果状态机（ShuffleTracker）：IDLE → REVEAL → BOX_DROP → SHUFFLE(×7) → DONE / FAILED
  3. 后台监听与追踪线程（ShuffleWatcher）：支持手动一键启动 / 停止，及可选被动自动检测亮牌画面。
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass

from . import overlay, screencap

ROWS, COLS, CELLS = 4, 6, 24
TOTAL_ROUNDS = 7
OPEN_TRIES = 3
REWARD_COUNTS = {"HRT": 1, "TOM": 4, "BIG": 12, "SML": 7}
# 纯 BMP 字符（Tcl/Tk 8.6 不支持 >U+FFFF 的补充平面 emoji），用于悬浮棋盘与日志
REWARD_LABELS = {
    "HRT": ("♥", "红心", "+1 生命"),
    "TOM": ("书", "属性书", "+3 全属性"),
    "BIG": ("500", "大金币", "500 金"),
    "SML": ("150", "小金币", "150 金"),
}
HIGH_VALUE = frozenset(("HRT", "TOM"))

TARGET_W, TARGET_H = 426, 240
ACTIVE_FPS = 30.0
AUTO_POLL_INTERVAL = 0.55    # 空闲时被动检测亮牌的轮询间隔（秒）；亮场景 <1ms 早退，CPU 极低
AUTO_POLL_DARK_INTERVAL = 0.35  # 暗地板场景（可能刚进入洗牌关）加密轮询，缩短首次识别延迟
AUTO_CONFIRM_DELAY = 0.20    # 首次命中后二次确认间隔（秒），连中两帧才自动启动，防误触
AUTO_COOLDOWN_SEC = 25.0     # 追踪结束后冷却时间（秒），避免同一局反复触发
REVEAL_TIMEOUT_SEC = 25.0    # 亮牌阶段超过此时间未见箱子落下则超时结束
DROP_TIMEOUT_SEC = 4.0       # 箱子落下阶段超时回退亮牌
SHUFFLE_QUIET_SEC = 5.0      # 洗牌中途静默超时（秒）
FOCUS_GRACE_SEC = 1.5        # 前台短暂抖动宽限（与 shopwatch 一致）

_CORNERS_UV = ((0.0, 0.0), (5.0, 0.0), (0.0, 3.0), (5.0, 3.0))


# ---------------------------------------------------------------- 透视单应性

def solve_homography(src: list[tuple[float, float]] | tuple[tuple[float, float], ...],
                     dst: list[tuple[float, float]] | tuple[tuple[float, float], ...]) -> list[float]:
    """4 组对应点求 3×3 透视单应性矩阵（9 元素行主序，h[8] = 1.0）。"""
    a_mat = []
    b_vec = []
    for (x, y), (u, v) in zip(src, dst):
        a_mat.append([x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y])
        b_vec.append(u)
        a_mat.append([0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y])
        b_vec.append(v)
    for i in range(8):
        piv = max(range(i, 8), key=lambda r: abs(a_mat[r][i]))
        a_mat[i], a_mat[piv] = a_mat[piv], a_mat[i]
        b_vec[i], b_vec[piv] = b_vec[piv], b_vec[i]
        d = a_mat[i][i]
        if abs(d) < 1e-12:
            d = 1e-12
        for j in range(i, 8):
            a_mat[i][j] /= d
        b_vec[i] /= d
        for r in range(8):
            if r != i:
                f = a_mat[r][i]
                for j in range(i, 8):
                    a_mat[r][j] -= f * a_mat[i][j]
                b_vec[r] -= f * b_vec[i]
    return b_vec + [1.0]


def apply_homography(h: list[float] | tuple[float, ...], x: float, y: float) -> tuple[float, float]:
    w = h[6] * x + h[7] * y + h[8]
    if abs(w) < 1e-12:
        w = 1e-12
    return (h[0] * x + h[1] * y + h[2]) / w, (h[3] * x + h[4] * y + h[5]) / w


# ---------------------------------------------------------------- 基础像素算子

def _integral_image(sc: list[float], w: int, h: int) -> list[float]:
    w1 = w + 1
    ii = [0.0] * (w1 * (h + 1))
    for y in range(h):
        rs = 0.0
        ri = y * w
        ro = (y + 1) * w1
        rp = y * w1
        for x in range(w):
            rs += sc[ri + x]
            ii[ro + x + 1] = ii[rp + x + 1] + rs
    return ii


def _ii_mean(ii: list[float], w: int, h: int, cx: float, cy: float, rx: int, ry: int) -> float:
    w1 = w + 1
    x0 = max(0, int(cx - rx))
    x1 = min(w, int(cx + rx + 1))
    y0 = max(0, int(cy - ry))
    y1 = min(h, int(cy + ry + 1))
    if x1 <= x0 or y1 <= y0:
        return 0.0
    return (ii[y1 * w1 + x1] - ii[y0 * w1 + x1] - ii[y1 * w1 + x0] + ii[y0 * w1 + x0]) / ((x1 - x0) * (y1 - y0))


def frame_motion(a: bytes | memoryview, b: bytes | memoryview, w: int, h: int) -> float:
    """竞技场中央 ROI 的快速稀疏帧差（过滤纯白浮层文字与亮绿血条，用于判断镜头稳定、箱子落下）。"""
    x0 = max(0, int(w * 0.5 - h * 0.62))
    x1 = min(w, int(w * 0.5 + h * 0.62))
    y0, y1 = int(h * 0.12), int(h * 0.74)
    s = 0
    cnt = 0
    step = max(4, int(round(h / 40.0)))
    for y in range(y0, y1, step):
        row = y * w * 3
        for x in range(x0, x1, step):
            p = row + x * 3
            r1, g1, b1 = a[p], a[p + 1], a[p + 2]
            r2, g2, b2 = b[p], b[p + 1], b[p + 2]
            if (r1 > 205 and g1 > 205 and b1 > 200) or (r2 > 205 and g2 > 205 and b2 > 200):
                continue
            if (g1 > r1 + 30 and g1 > 110) or (g2 > r2 + 30 and g2 > 110):
                continue
            s += abs(r1 - r2) + abs(g1 - g2) + abs(b1 - b2)
            cnt += 1
    return s / max(1, cnt * 3)


def _patch_warm(fr: bytes | memoryview, w: int, h: int, cx: float, cy: float,
                floor_rgb: tuple[int, int, int], rad: int = 4) -> float:
    ix, iy = int(round(cx)), int(round(cy))
    x0, x1 = max(0, ix - rad), min(w - 1, ix + rad)
    y0, y1 = max(0, iy - rad), min(h - 1, iy + rad)
    fr0, fg0, fb0 = floor_rgb
    s = 0.0
    cnt = 0
    for y in range(y0, y1 + 1, 2):
        row = y * w
        for x in range(x0, x1 + 1, 2):
            p = (row + x) * 3
            r, g, b = fr[p], fr[p + 1], fr[p + 2]
            if r >= g - 10 and r >= b + 5:
                s += max(0, r - fr0) + max(0, g - fg0) + max(0, b - fb0)
            cnt += 1
    return s / max(1, cnt)


def _patch_sad(fr1: bytes | memoryview, fr2: bytes | memoryview, w: int, h: int,
               cx: float, cy: float, rad: int = 5) -> float:
    ix, iy = int(round(cx)), int(round(cy))
    x0, x1 = max(0, ix - rad), min(w - 1, ix + rad)
    y0, y1 = max(0, iy - rad), min(h - 1, iy + rad)
    s = 0.0
    cnt = 0
    for y in range(y0, y1 + 1, 2):
        row = y * w
        for x in range(x0, x1 + 1, 2):
            p = (row + x) * 3
            r1, g1, b1 = fr1[p], fr1[p + 1], fr1[p + 2]
            r2, g2, b2 = fr2[p], fr2[p + 1], fr2[p + 2]
            # 跳过绿色血条干扰像素
            if (g1 > r1 + 25 and g1 > 100) or (g2 > r2 + 25 and g2 > 100):
                continue
            s += abs(r1 - r2) + abs(g1 - g2)
            cnt += 1
    return s / max(1, cnt)


# ---------------------------------------------------------------- 亮牌画面被动检测与地面网格拟合

def _box_params_from_h(h_box: list[float] | tuple[float, ...]) -> tuple[float, float, float, float, float]:
    """从箱顶单应性矩阵反算 (cx, y0, y3, dx0, dx3)，用于约束地面亮牌网格的透视配准范围。"""
    x00, y00 = apply_homography(h_box, 0.0, 0.0)
    x50, y50 = apply_homography(h_box, 5.0, 0.0)
    x03, y03 = apply_homography(h_box, 0.0, 3.0)
    x53, y53 = apply_homography(h_box, 5.0, 3.0)
    cx = 0.25 * (x00 + x50 + x03 + x53)
    return cx, 0.5 * (y00 + y50), 0.5 * (y03 + y53), (x50 - x00) / 5.0, (x53 - x03) / 5.0


def fit_reveal_grid(fr: bytes | memoryview, w: int, h: int,
                    init_box_params: tuple[float, float, float, float, float] | None = None
                    ) -> tuple[list[float] | None, dict]:
    """拟合地面亮牌 4×6 透视网格（z=0 平面），兼容标准实机镜头与拉远镜头、高画质雾效亮度差异。

    当传入 init_box_params（来自箱顶拟合）时，在箱顶正下方有界区间内精修，保证与箱阵严格一一对应。
    返回 (homography_or_None, diag_dict)。
    """
    x_lo = max(0, int(w * 0.5 - h * 0.62))
    x_hi = min(w, int(w * 0.5 + h * 0.62))
    lums = []
    step = max(4, int(round(h / 30.0)))
    for y in range(int(h * 0.14), int(h * 0.78), step):
        row = y * w * 3
        for x in range(x_lo, x_hi, step):
            p = row + x * 3
            lums.append(fr[p] + fr[p + 1] + fr[p + 2])
    if not lums:
        return None, {"med_lum": 999, "score": 0.0, "hits": 0, "dark": 0, "v_dark": 0}
    lums.sort()
    med_lum = lums[len(lums) // 2]
    if init_box_params is None and med_lum > 155:
        return None, {"med_lum": med_lum, "score": 0.0, "hits": 0, "dark": 0, "v_dark": 0}

    rx0 = max(0, int(w * 0.5 - h * 0.74))
    rx1 = min(w, int(w * 0.5 + h * 0.74))
    ry0 = int(h * 0.08)
    ry1 = int(h * 0.84)
    sc = [0.0] * (w * h)
    # 相对地板中位亮度的自适应门限：高画质雾效/伽马偏亮时仍能突出 24 块地面亮垫
    thr = max(135, med_lum + 68)
    for y in range(ry0, ry1):
        row = y * w
        for x in range(rx0, rx1):
            p = (row + x) * 3
            r, g, b = fr[p], fr[p + 1], fr[p + 2]
            lum = r + g + b
            if lum > thr and (g - r) < 18:
                # 排除高光纯白横幅/字幕文字
                if r > 215 and g > 215 and b > 210 and max(r, g, b) - min(r, g, b) < 18:
                    continue
                sc[row + x] = min(250.0, (lum - med_lum) * 0.55)
    ii = _integral_image(sc, w, h)
    pr = max(3, int(round(h * 5.0 / 240.0)))
    nr = max(2, int(round(h * 3.0 / 240.0)))

    def eval_cand(cx: float, y0: float, y3: float, dx0: float, dx3: float) -> tuple[float, int, int, int]:
        if dx0 <= 0 or dx3 < dx0 * 1.18 or dx3 > dx0 * 1.65 or y3 - y0 < h * 0.28:
            return -1e9, 0, 0, 0
        if (cx - 2.5 * dx3) < rx0 + 2 or (cx + 2.5 * dx3) > rx1 - 2 or y0 < ry0 + 2 or y3 > ry1 - 2:
            return -1e9, 0, 0, 0
        if init_box_params is not None:
            bcx, by0, by3, bdx0, bdx3 = init_box_params
            # 地面亮垫位于箱顶（+Z）正下方：纵坐标偏低，且因透视距镜头更远、横向间距略窄
            if abs(cx - bcx) > h * 0.08:
                return -1e9, 0, 0, 0
            if not (by0 + h * 0.015 <= y0 <= by0 + h * 0.12):
                return -1e9, 0, 0, 0
            if not (by3 + h * 0.010 <= y3 <= by3 + h * 0.10):
                return -1e9, 0, 0, 0
            if not (bdx0 * 0.80 <= dx0 <= bdx0 * 1.03):
                return -1e9, 0, 0, 0
            if not (bdx3 * 0.78 <= dx3 <= bdx3 * 1.03):
                return -1e9, 0, 0, 0
        hm = solve_homography(
            _CORNERS_UV,
            ((cx - 2.5 * dx0, y0), (cx + 2.5 * dx0, y0),
             (cx - 2.5 * dx3, y3), (cx + 2.5 * dx3, y3)),
        )
        pos_hits = h_dark = v_dark = 0
        ps = ns = miss_pen = 0.0
        for r in range(ROWS):
            for c in range(COLS):
                x, y = apply_homography(hm, float(c), float(r))
                v = _ii_mean(ii, w, h, x, y, pr, pr)
                ps += v
                if v > 20.0:
                    pos_hits += 1
                elif v < 12.0:
                    miss_pen += (12.0 - v)
            for c in range(COLS - 1):
                x, y = apply_homography(hm, c + 0.5, float(r))
                v = _ii_mean(ii, w, h, x, y, nr, nr)
                ns += v
                if v < 8.0:
                    h_dark += 1
        for r in range(ROWS - 1):
            for c in range(COLS):
                x, y = apply_homography(hm, float(c), r + 0.5)
                v = _ii_mean(ii, w, h, x, y, nr, nr)
                ns += v
                if v < 8.0:
                    v_dark += 1
        score = ps / CELLS - 1.2 * (ns / 38.0) - miss_pen / CELLS * 0.8
        return score, pos_hits, h_dark + v_dark, v_dark

    best_sc, best_hits, best_dark, best_vd = -1e9, 0, 0, 0
    best_p: tuple[float, float, float, float, float] | None = None
    if init_box_params is not None:
        bcx, by0, by3, bdx0, bdx3 = init_box_params
        for dy0 in (0.04, 0.065, 0.09):
            for dy3 in (0.03, 0.05, 0.075):
                for sdx in (0.90, 0.96):
                    cand = (bcx, by0 + dy0 * h, by3 + dy3 * h, bdx0 * sdx, bdx3 * sdx)
                    sc_v, hits_v, dark_v, vd_v = eval_cand(*cand)
                    if sc_v > best_sc:
                        best_sc, best_hits, best_dark, best_vd, best_p = sc_v, hits_v, dark_v, vd_v, cand
    else:
        cx0 = w * 0.50
        for y0_f in (0.16, 0.195, 0.23, 0.265):
            for y3_f in (0.55, 0.595, 0.64, 0.69):
                if not (0.32 <= y3_f - y0_f <= 0.52):
                    continue
                for dx0_h in (0.130, 0.143, 0.158, 0.175):
                    for ratio in (1.35, 1.43):
                        cand = (cx0, y0_f * h, y3_f * h, dx0_h * h, dx0_h * ratio * h)
                        sc_v, hits_v, dark_v, vd_v = eval_cand(*cand)
                        if sc_v > best_sc:
                            best_sc, best_hits, best_dark, best_vd, best_p = sc_v, hits_v, dark_v, vd_v, cand

    if best_p is None:
        return None, {"med_lum": med_lum, "score": 0.0, "hits": 0, "dark": 0, "v_dark": 0}

    # 非洗牌普通战斗/菜单画面粗搜得分很低，直接跳过精修以降低空闲 CPU 占用
    p = list(best_p)
    if init_box_params is not None or best_sc >= 12.0:
        scale_step = h / 240.0
        steps = (3.0 * scale_step, 1.2 * scale_step, 0.4 * scale_step) if init_box_params else (4.0 * scale_step, 1.5 * scale_step)
        for step_sz in steps:
            for _ in range(3):
                improved = False
                for k in range(5):
                    s = step_sz * (0.35 if k >= 3 else 1.0)
                    for d in (-s, s):
                        p2 = list(p)
                        p2[k] += d
                        sc_v, hits_v, dark_v, vd_v = eval_cand(*p2)
                        if sc_v > best_sc + 0.05:
                            best_sc, best_hits, best_dark, best_vd, p, improved = sc_v, hits_v, dark_v, vd_v, p2, True
                if not improved:
                    break

    cx, y0, y3, dx0, dx3 = p
    hm = solve_homography(
        _CORNERS_UV,
        ((cx - 2.5 * dx0, y0), (cx + 2.5 * dx0, y0),
         (cx - 2.5 * dx3, y3), (cx + 2.5 * dx3, y3)),
    )
    return hm, {"med_lum": med_lum, "score": round(best_sc, 1), "hits": best_hits,
                "dark": best_dark, "v_dark": best_vd, "params": tuple(p)}


def _check_box_wall(fr: bytes | memoryview, w: int, h: int, hm: list[float] | tuple[float, ...]
                    ) -> tuple[bool, float, float, int]:
    """比较每格正下方 (c, r+0.42) 与横向地板暗缝 (c+0.5, r) 的原始亮度与暖度差。

    平铺亮牌垫正下方是空地板（与横向暗缝亮度一致，dl ≈ 0、dw ≈ 0）；
    立体木箱正下方是箱体前壁（明显比地板更亮更暖，dl >= 25、hits >= 11）。
    同一帧内相对比较，对亮度、伽马和 4K 高对比度完全不变。
    """
    rad = max(2, int(round(h * 2.0 / 240.0)))

    def patch_lw(cx: float, cy: float) -> tuple[float, float]:
        ix, iy = int(round(cx)), int(round(cy))
        sl = sw = cnt = 0.0
        for yy in range(max(0, iy - rad), min(h, iy + rad + 1)):
            row = yy * w
            for xx in range(max(0, ix - rad), min(w, ix + rad + 1)):
                p = (row + xx) * 3
                r, g, b = fr[p], fr[p + 1], fr[p + 2]
                sl += r + g + b
                sw += max(0, r - b)
                cnt += 1.0
        return sl / max(1.0, cnt), sw / max(1.0, cnt)

    hl: list[float] = []
    hw: list[float] = []
    for r in range(ROWS):
        for c in range(COLS - 1):
            x, y = apply_homography(hm, c + 0.5, float(r))
            l_v, w_v = patch_lw(x, y)
            hl.append(l_v)
            hw.append(w_v)
    hl.sort()
    hw.sort()
    fl_l = hl[len(hl) // 2] if hl else 0.0
    fl_w = hw[len(hw) // 2] if hw else 0.0

    dls: list[float] = []
    dws: list[float] = []
    hits = 0
    for r in range(ROWS):
        for c in range(COLS):
            x, y = apply_homography(hm, float(c), r + 0.42)
            if 0 <= x < w and 0 <= y < h:
                l_v, w_v = patch_lw(x, y)
                dl = l_v - fl_l
                dw = w_v - fl_w
                dls.append(dl)
                dws.append(dw)
                if dl > 35.0 or dw > 14.0:
                    hits += 1
    dls.sort()
    dws.sort()
    med_dl = dls[len(dls) // 2] if dls else 0.0
    med_dw = dws[len(dws) // 2] if dws else 0.0
    is_boxes = (med_dl >= 16.0 and hits >= 9) or (med_dw >= 2.2 and med_dl >= 12.0)
    return is_boxes, round(med_dl, 1), round(med_dw, 1), hits


def detect_reveal_screen(fr: bytes | memoryview, w: int, h: int) -> tuple[bool, dict]:
    """检测当前帧是否为「神秘洗牌」6 秒亮牌画面（暗色地板 + 4×6 地面亮垫 + 无 3D 箱体前壁）。

    全部横向坐标以画面高度 h 相对中心 w*0.5 计算，兼容 16:9 / 16:10 / 21:9 及不同镜头高度；
    结合纵向暗缝 v_dark 与同帧相对 3D 箱壁特征 _check_box_wall，即使在高对比度 4K 下也绝不把立体木箱误判为亮牌。
    返回 (is_reveal, diag_dict)。
    """
    hm, diag = fit_reveal_grid(fr, w, h)
    if (hm is None or diag["score"] <= 30.0 or diag["hits"] < 18
            or diag["dark"] < 22 or diag["v_dark"] < 10):
        diag["wall_dl"] = 0.0
        diag["wall_hits"] = 0
        return False, diag
    is_boxes, med_dl, med_dw, wh = _check_box_wall(fr, w, h, hm)
    diag["wall_dl"] = med_dl
    diag["wall_dw"] = med_dw
    diag["wall_hits"] = wh
    return (not is_boxes), diag


# ---------------------------------------------------------------- 自动 4×6 箱阵透视拟合

def auto_fit_box_grid(fr: bytes | memoryview, w: int, h: int) -> tuple[list[float], dict]:
    """在落定箱子画面上自动拟合 4×6 透视单应性矩阵（自适应地板亮度 + 积分图粗搜 + 坐标下降精修）。"""
    x_lo = max(0, int(w * 0.5 - h * 0.74))
    x_hi = min(w, int(w * 0.5 + h * 0.74))
    # 标准实机镜头下第 0 行箱顶位于 ~0.12*H，y_lo 须足够低以免裁掉第 0 行导致整体下移一行
    y_lo, y_hi = int(h * 0.05), int(h * 0.84)
    lums = []
    step_l = max(4, int(round(h / 30.0)))
    lx0 = max(0, int(w * 0.5 - h * 0.62))
    lx1 = min(w, int(w * 0.5 + h * 0.62))
    for y in range(int(h * 0.14), int(h * 0.78), step_l):
        row = y * w * 3
        for x in range(lx0, lx1, step_l):
            p = row + x * 3
            lums.append(fr[p] + fr[p + 1] + fr[p + 2])
    lums.sort()
    med_lum = lums[len(lums) // 2] if lums else 40
    # 相对地板中位亮度的自适应门限：高画质 4K 雾效/高亮度下暗缝仍清晰可辨
    thr = max(130, med_lum + 55)
    lum_bias = max(0.0, med_lum - 60) * 0.25

    sc = [0.0] * (w * h)
    for y in range(y_lo, y_hi):
        row = y * w
        for x in range(x_lo, x_hi):
            p = (row + x) * 3
            r, g, b = fr[p], fr[p + 1], fr[p + 2]
            if (r + g + b) > thr and (g - r) < 18 and r >= b + 10:
                sc[row + x] = min(250.0, max(0.0, (r + g) * 0.5 - 0.3 * b - lum_bias))
    ii = _integral_image(sc, w, h)
    prx = max(3, int(round(h * 5.0 / 240.0)))
    pry = max(4, int(round(h * 6.0 / 240.0)))
    nr = max(2, int(round(h * 3.0 / 240.0)))

    def eval_p(cx: float, y0: float, y3: float, dx0: float, dx3: float, detail: bool = False):
        if dx0 <= 0 or dx3 < dx0 * 1.18 or dx3 > dx0 * 1.68 or y3 - y0 < h * 0.28:
            return (-1e9, 0, 0, 0.0, 0) if detail else -1e9
        hm = solve_homography(
            _CORNERS_UV,
            ((cx - 2.5 * dx0, y0), (cx + 2.5 * dx0, y0),
             (cx - 2.5 * dx3, y3), (cx + 2.5 * dx3, y3)),
        )
        ps = ns = miss_pen = 0.0
        pos_hits = 0
        neg_dark = 0
        cell_vals: list[float] = []
        row_hits = [0, 0, 0, 0]
        for r in range(ROWS):
            for c in range(COLS):
                x, y = apply_homography(hm, float(c), float(r))
                if not (x_lo < x < x_hi and y_lo < y < y_hi):
                    return (-1e9, 0, 0, 0.0, 0) if detail else -1e9
                v = _ii_mean(ii, w, h, x, y, prx, pry)
                ps += v
                cell_vals.append(v)
                if v > 32.0:
                    pos_hits += 1
                if v > 16.0:
                    row_hits[r] += 1
                else:
                    miss_pen += (16.0 - v)
            for c in range(COLS - 1):
                x, y = apply_homography(hm, c + 0.5, float(r))
                v = _ii_mean(ii, w, h, x, y, nr, nr)
                ns += v
                if v < 12.0:
                    neg_dark += 1
        for r in range(ROWS - 1):
            for c in range(COLS):
                x, y = apply_homography(hm, float(c), r + 0.5)
                v = _ii_mean(ii, w, h, x, y, nr, nr)
                ns += v
                if v < 12.0:
                    neg_dark += 1
        val = ps / CELLS - 0.85 * (ns / 38.0) - miss_pen / CELLS * 1.2
        if detail:
            cell_vals.sort()
            # 用第 3 小格（容忍最多 2 个箱子被英雄模型遮挡）+ 每行最少可见箱数，防错位一行
            return val, pos_hits, neg_dark, cell_vals[2], min(row_hits)
        return val

    best_val = -1e9
    best_p = [w * 0.50, 0.16 * h, 0.56 * h, 0.150 * h, 0.150 * 1.40 * h]
    cx0 = w * 0.50
    for y0_f in (0.10, 0.13, 0.17, 0.21, 0.25):
        for y3_f in (0.50, 0.55, 0.60, 0.65, 0.71):
            if not (0.30 <= y3_f - y0_f <= 0.56):
                continue
            for dx0_h in (0.128, 0.142, 0.156, 0.172):
                for ratio in (1.32, 1.41, 1.50):
                    cand = [cx0, y0_f * h, y3_f * h, dx0_h * h, dx0_h * ratio * h]
                    v = eval_p(*cand)
                    if v > best_val:
                        best_val, best_p = v, cand

    p = list(best_p)
    bval = best_val
    scale_step = h / 240.0
    for step in (4.0 * scale_step, 1.5 * scale_step, 0.5 * scale_step):
        improved = True
        while improved:
            improved = False
            for k in range(5):
                s = step * (0.35 if k >= 3 else 1.0)
                for d in (-s, s):
                    p2 = list(p)
                    p2[k] += d
                    v = eval_p(*p2)
                    if v > bval + 1e-4:
                        bval, p, improved = v, p2, True

    val, hits, dark, p2_val, min_row_hits = eval_p(*p, detail=True)
    cx, y0, y3, dx0, dx3 = p
    hm = solve_homography(
        _CORNERS_UV,
        ((cx - 2.5 * dx0, y0), (cx + 2.5 * dx0, y0),
         (cx - 2.5 * dx3, y3), (cx + 2.5 * dx3, y3)),
    )
    return hm, {"score": round(val, 1), "hits": hits, "dark": dark, "min_p": round(p2_val, 1),
                "min_row_hits": min_row_hits, "med_lum": med_lum, "params": tuple(p)}


# ---------------------------------------------------------------- 亮牌期 24 格分类器

def find_floor_offset(h_box: list[float], fr_rev: bytes | memoryview, w: int, h: int) -> float:
    """箱顶到地板亮垫的纵向透视偏移比例（箱子比地面奖励高出一截）。"""
    rdx = [apply_homography(h_box, 1.0, float(r))[0] - apply_homography(h_box, 0.0, float(r))[0] for r in range(ROWS)]
    best_sc, best_ky = -1e9, 0.40
    rad = max(2, int(round(h * 3.0 / 240.0)))
    for ky_100 in range(15, 60, 2):
        ky = ky_100 / 100.0
        sc = 0.0
        for r in range(ROWS):
            dy = ky * rdx[r]
            for c in range(COLS):
                x, y = apply_homography(h_box, float(c), float(r))
                ix, iy = int(round(x)), int(round(y + dy))
                for yy in range(iy - rad, iy + rad + 1):
                    if not (0 <= yy < h):
                        continue
                    row = yy * w
                    for xx in range(ix - rad, ix + rad + 1):
                        if 0 <= xx < w:
                            p = (row + xx) * 3
                            lum = fr_rev[p] + fr_rev[p + 1] + fr_rev[p + 2]
                            if lum > 150:
                                sc += lum
        if sc > best_sc:
            best_sc, best_ky = sc, ky
    return best_ky


def classify_reveal(h_box: list[float], rev_frames: list[bytes | memoryview], w: int, h: int
                    ) -> tuple[list[str], list[tuple[float, float, float, float]]]:
    """亮牌多帧 24 格分类：锚定末帧剔除移镜旧帧 + 逐格过滤绿色血条帧 + 像素级中位数 + 全局定额约束。

    全局定额（Valve 官方脚本严格固定）：1 HRT → 12 BIG → 4 TOM → 7 SML。
    其中属性书特征兼顾深蓝封面（b >= 68, b - r >= 4）与银白书页，同时排斥高光纯白横幅文字。
    """
    fsz = w * h * 3
    ref = rev_frames[-1]
    step_p = max(31, (fsz // 2400) | 1)
    clean_frs = []
    for fr in rev_frames:
        diff = sum(abs(ref[p] - fr[p]) for p in range(0, fsz, step_p)) / max(1, (fsz + step_p - 1) // step_p)
        if diff < 9.0:
            clean_frs.append(fr)
    if not clean_frs:
        clean_frs = [ref]

    # 优先直接在亮牌末帧上拟合地面（z=0）单应性矩阵，消除标准实机镜头下箱顶与地面的 3D 横向透视视差
    h_rev, rdiag = fit_reveal_grid(ref, w, h, init_box_params=_box_params_from_h(h_box))
    use_h_rev = (h_rev is not None and rdiag["score"] > 25.0 and rdiag["hits"] >= 18)
    if use_h_rev:
        rdx = [apply_homography(h_rev, 1.0, float(r))[0] - apply_homography(h_rev, 0.0, float(r))[0]
               for r in range(ROWS)]
    else:
        ky = find_floor_offset(h_box, ref, w, h)
        rdx = [apply_homography(h_box, 1.0, float(r))[0] - apply_homography(h_box, 0.0, float(r))[0]
               for r in range(ROWS)]
    hp_above = max(6, int(round(h * 10.0 / 240.0)))

    feats: list[tuple[float, float, float, float]] = []
    for i in range(CELLS):
        r_idx, c_idx = divmod(i, COLS)
        if use_h_rev:
            sx, sy = apply_homography(h_rev, float(c_idx), float(r_idx))
            ix = int(round(sx))
            iy = int(round(sy - 0.04 * rdx[r_idx]))
        else:
            sx, sy = apply_homography(h_box, float(c_idx), float(r_idx))
            ix = int(round(sx))
            iy = int(round(sy + ky * rdx[r_idx] * 0.85))
        rad = max(5, int(round(rdx[r_idx] * 0.24)))

        # 逐格统计上方绿色血条像素数，优先取无英雄遮挡的帧
        hp_counts = []
        for fr in clean_frs:
            hp_px = 0
            for y in range(max(0, iy - rad - hp_above), min(h, iy + 2)):
                row = y * w
                for x in range(max(0, ix - rad - 2), min(w, ix + rad + 3)):
                    p = (row + x) * 3
                    r, g, b = fr[p], fr[p + 1], fr[p + 2]
                    if g > 130 and g - r > 45 and g - b > 45:
                        hp_px += 1
            hp_counts.append(hp_px)
        min_hp = min(hp_counts)
        slot_frs = [fr for fr, hp in zip(clean_frs, hp_counts) if hp <= min_hp + 2]
        m = len(slot_frs) // 2

        red_s = gold_px = gold_s = gold_soft = blue_s = cool_s = 0.0
        for dy in range(-rad, rad + 1):
            y = iy + dy
            if not (0 <= y < h):
                continue
            row = y * w
            for dx in range(-rad, rad + 1):
                x = ix + dx
                if not (0 <= x < w):
                    continue
                off0 = (row + x) * 3
                if len(slot_frs) == 1:
                    r, g, b = slot_frs[0][off0], slot_frs[0][off0 + 1], slot_frs[0][off0 + 2]
                else:
                    r = sorted(fr[off0] for fr in slot_frs)[m]
                    g = sorted(fr[off0 + 1] for fr in slot_frs)[m]
                    b = sorted(fr[off0 + 2] for fr in slot_frs)[m]
                # 红心
                if r > 105 and (r - g) > 50 and (r - b) > 55:
                    red_s += (r - g) + (r - b)
                # 大/小金币
                if r > 165 and g > 140 and (r - b) > 55 and (g - b) > 40:
                    gold_px += 1.0
                    gold_s += (r + g - 2 * b)
                elif r > 135 and g > 110 and (r - b) > 42 and (g - b) > 25:
                    gold_soft += 1.0
                # 属性书：深蓝封面 + 银灰书页（排斥高光纯白横幅文字与绿色血条）
                if (g - r) < 25 and not (r > 205 and g > 205 and b > 195):
                    if b >= 68 and (b - r) >= 4:
                        blue_s += (b - r) * 3.0 + b * 0.5
                    if b >= 75 and (b - r) >= -14 and (r + g + b) >= 215:
                        cool_s += b + max(0, b - r + 20)

        area_norm = (rdx[r_idx] / 40.0) ** 2
        if area_norm < 0.05:
            area_norm = 0.05
        tome_score = ((blue_s * 1.5 + cool_s * 0.6) / area_norm
                      - 80.0 * (gold_px / area_norm)
                      - 18.0 * (gold_soft / area_norm))
        feats.append((red_s / area_norm, tome_score, gold_px / area_norm, gold_s / area_norm))

    labels = [""] * CELLS
    rem = set(range(CELLS))
    hrt = max(rem, key=lambda i: feats[i][0])
    labels[hrt] = "HRT"
    rem.remove(hrt)
    bigs = sorted(rem, key=lambda i: (feats[i][2], feats[i][3]), reverse=True)[:REWARD_COUNTS["BIG"]]
    for bi in bigs:
        labels[bi] = "BIG"
        rem.remove(bi)
    tomes = sorted(rem, key=lambda i: feats[i][1], reverse=True)[:REWARD_COUNTS["TOM"]]
    for ti in tomes:
        labels[ti] = "TOM"
        rem.remove(ti)
    for si in rem:
        labels[si] = "SML"
    return labels, feats


# ---------------------------------------------------------------- 单轮洗牌联合匹配求解器

def solve_joint(stay_w: list[float], edge_w: dict[tuple[int, int], float],
                allowed_stays: tuple[int, ...] = (2, 4, 6), max_nodes: int = 50000
                ) -> tuple[float, tuple[list[tuple[int, int]], list[int]]]:
    """8-邻域 24 节点最大权匹配 + 静止节点联合分支定界求解（带节点上限与贪心兜底）。"""
    nad: list[list[tuple[float, int]]] = [[] for _ in range(CELLS)]
    for (u, v), w in edge_w.items():
        nad[u].append((w, v))
        nad[v].append((w, u))
    for u in range(CELLS):
        nad[u].sort(reverse=True)
    max_node = [max(stay_w[u], 0.5 * nad[u][0][0] if nad[u] else -1e9) for u in range(CELLS)]
    best_score = [-1e18]
    best_res: list[tuple[list[tuple[int, int]], list[int]] | None] = [None]
    nodes = [0]

    def dfs(rem_mask: int, stays_left: int, cur_score: float,
            pairs: list[tuple[int, int]], stayed: list[int]) -> None:
        nodes[0] += 1
        if nodes[0] > max_nodes:
            return
        if rem_mask == 0:
            if cur_score > best_score[0]:
                best_score[0] = cur_score
                best_res[0] = (list(pairs), list(stayed))
            return
        ub = 0.0
        best_u = -1
        best_prio = 1e18
        rem_cnt = 0
        m = rem_mask
        while m:
            lsb = m & -m
            u = lsb.bit_length() - 1
            m ^= lsb
            rem_cnt += 1
            ub += max_node[u]
            deg = 0
            for _, v in nad[u]:
                if rem_mask & (1 << v):
                    deg += 1
            if deg == 0 and stays_left == 0:
                return
            prio = deg + (0.0 if stays_left == 0 else 0.5)
            if prio < best_prio:
                best_prio = prio
                best_u = u
        if stays_left > rem_cnt or (rem_cnt - stays_left) % 2 != 0:
            return
        if cur_score + ub <= best_score[0]:
            return

        u = best_u
        m_u = rem_mask ^ (1 << u)
        actions: list[tuple[float, int]] = []
        if stays_left > 0:
            actions.append((stay_w[u], -1))
        for w, v in nad[u]:
            if m_u & (1 << v):
                actions.append((w - max_node[v], v))
        actions.sort(reverse=True)
        for _, v in actions:
            if nodes[0] > max_nodes:
                return
            if v == -1:
                stayed.append(u)
                dfs(m_u, stays_left - 1, cur_score + stay_w[u], pairs, stayed)
                stayed.pop()
            else:
                k = (u, v) if u < v else (v, u)
                pairs.append((u, v))
                dfs(m_u ^ (1 << v), stays_left, cur_score + edge_w[k], pairs, stayed)
                pairs.pop()

    for st in allowed_stays:
        dfs((1 << CELLS) - 1, st, -0.8 * abs(st - 4), [], [])

    if best_res[0] is not None:
        return best_score[0], best_res[0]

    # 极端噪声/非洗牌画面触顶时的安全贪心兜底
    used: set[int] = set()
    g_pairs: list[tuple[int, int]] = []
    for (u, v), w in sorted(edge_w.items(), key=lambda kv: kv[1], reverse=True):
        if u not in used and v not in used and w > stay_w[u] + stay_w[v]:
            used.add(u)
            used.add(v)
            g_pairs.append((u, v))
    g_stay = [i for i in range(CELLS) if i not in used]
    return 0.0, (g_pairs, g_stay)


# ---------------------------------------------------------------- 在线因果追踪状态机

def _build_edges(h_box: list[float]) -> list[tuple[int, int, float, list[tuple[float, list[tuple[float, float]]]]]]:
    edges = []
    for i in range(CELLS):
        ri, ci = divmod(i, COLS)
        for j in range(i + 1, CELLS):
            rj, cj = divmod(j, COLS)
            dr, dc = rj - ri, cj - ci
            if abs(dr) <= 1 and abs(dc) <= 1:
                d = math.hypot(dc, dr)
                px, py = -dr / d, dc / d
                pts = []
                for frac in (0.28, 0.40, 0.50, 0.60, 0.72):
                    u0, v0 = ci + dc * frac, ri + dr * frac
                    if frac in (0.40, 0.50, 0.60):
                        pts.append((frac, [
                            apply_homography(h_box, u0, v0),
                            apply_homography(h_box, u0 + 0.14 * px, v0 + 0.14 * py),
                            apply_homography(h_box, u0 - 0.14 * px, v0 - 0.14 * py),
                        ]))
                    else:
                        pts.append((frac, [apply_homography(h_box, u0, v0)]))
                edges.append((i, j, d, pts))
    return edges


class ShuffleTracker:
    """单局「神秘洗牌」在线因果状态机（纯逻辑，输入带时间戳的 RGB24 帧）。

    状态流转：REVEAL → BOX_DROP → SHUFFLE (1..7 轮) → DONE（或超时进入 FAILED）。
    全部时序门限基于真实秒数 ts，自动适应 15 / 20 / 25 / 30 FPS 及抖动帧率。
    """

    def __init__(self, w: int, h: int, auto_triggered: bool = False, log=None) -> None:
        self.w = int(w)
        self.h = int(h)
        self.auto_triggered = bool(auto_triggered)
        self.log = log or (lambda *a: None)
        self.state = "REVEAL"
        self.round_num = 0
        self.init_board: list[str] | None = None
        self.board: list[str] | None = None
        self.error: str | None = None
        self.partial = False
        self.started_at: float | None = None
        self.done_at: float | None = None

        self._prev_fr: bytes | memoryview | None = None
        self._rev_buf: list[bytes | memoryview] = []
        self._rev_locked = False
        self._still_rev = 0
        self._last_rev_t = -1e9
        self._drop_hot = 0
        self._drop_entered_t = 0.0
        self._drop_still_n = 0
        self._drop_still_t = 0.0
        self._last_confirm_t = -1e9
        self._last_ref_check_t = -1e9
        self._frames_seen = 0
        self._max_mot = 0.0
        self._drop_entries = 0
        self._confirm_tries = 0
        self._last_reject = ""

        self._h_box: list[float] | None = None
        self._slots_xy: list[tuple[float, float]] = []
        self._edges = []
        self._floor_rgb: tuple[int, int, int] = (20, 22, 16)
        self._f_ref: bytes | memoryview | None = None
        self._base_e: list[float] = []

        self._in_round = False
        self._round_buf: list[bytes | memoryview] = []
        self._round_ts: list[float] = []
        self._still_n = 0
        self._still_t = 0.0
        self._last_round_t = 0.0

        # 按高度自适应采样半径（h=240 时与标定参数完全一致）
        self._rad_warm = max(3, int(round(self.h * 4.0 / 240.0)))
        self._rad_sad = max(4, int(round(self.h * 5.0 / 240.0)))

    def seed_reveal(self, fr: bytes | memoryview, ts: float) -> None:
        """被动自动检测命中后预置亮牌帧（避免丢掉最初 1~2 帧）。"""
        if self.started_at is None:
            self.started_at = ts
        self._rev_buf.append(fr)
        if len(self._rev_buf) > 14:
            self._rev_buf.pop(0)
        self._prev_fr = fr
        self._last_rev_t = ts
        self._still_rev = 2

    def feed(self, fr: bytes | memoryview, ts: float) -> str:
        """喂入一帧 RGB24 数据（长 w*h*3）及时间戳 ts（秒），返回当前状态。"""
        if self.state in ("DONE", "FAILED"):
            return self.state
        if self.started_at is None:
            self.started_at = ts
        if self._prev_fr is None:
            self._prev_fr = fr
            return self.state

        w, h = self.w, self.h
        mot = frame_motion(self._prev_fr, fr, w, h)
        self._frames_seen += 1
        if mot > self._max_mot:
            self._max_mot = mot

        if self.state == "REVEAL":
            if ts - self.started_at > REVEAL_TIMEOUT_SEC:
                diag_note = (f"（{self._frames_seen} 帧，最大帧差 {self._max_mot:.1f}，"
                             f"入落箱 {self._drop_entries} 次，校验 {self._confirm_tries} 次"
                             f"{'，最近拒绝：' + self._last_reject if self._last_reject else ''}）")
                self._fail("超时未检测到箱子落下，已自动取消", ts, log_detail=diag_note)
            elif mot < 6.8:
                self._still_rev += 1
                self._drop_hot = 0
                ref_diff = 0.0
                if (self._still_rev >= 2 and self._rev_buf and mot < 3.8
                        and (ts - self._last_ref_check_t) >= 0.35):
                    self._last_ref_check_t = ts
                    ref_diff = frame_motion(self._rev_buf[-1], fr, w, h)
                    if ref_diff >= 9.5:
                        # 即使中途掉帧/卡顿错过了箱子下落的动态瞬间，也能通过与亮牌帧的显著差异直接确认箱子落定
                        self._try_confirm_boxes(fr, ts, from_drop=False)
                if (self.state == "REVEAL" and not self._rev_locked and ref_diff < 9.5
                        and self._still_rev >= 2 and (ts - self._last_rev_t >= 0.30 or not self._rev_buf)):
                    self._rev_buf.append(fr)
                    self._last_rev_t = ts
                    if len(self._rev_buf) > 14:
                        self._rev_buf.pop(0)
            else:
                if mot > 8.5 and not self._rev_buf and self._still_rev >= 1:
                    self._rev_buf.append(self._prev_fr)
                self._still_rev = 0
                if len(self._rev_buf) >= 1:
                    self._drop_hot += 1
                    if self._drop_hot >= 2 or mot > 8.5:
                        self.state = "BOX_DROP"
                        self._drop_entries += 1
                        self._rev_locked = True
                        self._drop_entered_t = ts
                        self._drop_still_n = 0
                        self._drop_still_t = 0.0
                        self._drop_hot = 0
                else:
                    self._drop_hot = 0

        elif self.state == "BOX_DROP":
            elapsed_drop = ts - self._drop_entered_t
            if elapsed_drop > DROP_TIMEOUT_SEC:
                self.state = "REVEAL"
                self._still_rev = 0
                self._drop_still_n = 0
            else:
                # 4K 高画质下英雄走动/草叶/技能粒子会让落定瞬间的全屏帧差略高于低画质录像
                still_thr = 3.8 if elapsed_drop < 0.85 else 5.2
                if mot < still_thr:
                    if self._drop_still_n == 0:
                        self._drop_still_t = ts
                    self._drop_still_n += 1
                    if (self._drop_still_n >= 2 and (ts - self._drop_still_t) >= 0.08
                            and (ts - self._last_confirm_t) >= 0.08):
                        self._last_confirm_t = ts
                        self._try_confirm_boxes(fr, ts, from_drop=True)
                else:
                    self._drop_still_n = 0

        elif self.state == "SHUFFLE":
            self._step_shuffle(fr, ts)

        self._prev_fr = fr
        return self.state

    def _try_confirm_boxes(self, fr: bytes | memoryview, ts: float, from_drop: bool = True) -> None:
        w, h = self.w, self.h
        self._confirm_tries += 1
        if detect_reveal_screen(fr, w, h)[0]:
            # 确认仍是平铺亮牌画面（例如进场移镜前就手动启动，或亮牌期放技能触发了帧差）：
            # 若旧缓冲不是亮牌画面则重建，否则继续追加，不污染已采亮牌帧
            if not self._rev_buf or frame_motion(self._rev_buf[-1], fr, w, h) > 9.0:
                self._rev_buf = [fr]
            else:
                self._rev_buf.append(fr)
                if len(self._rev_buf) > 14:
                    self._rev_buf.pop(0)
            self.state = "REVEAL"
            self._rev_locked = False
            self._last_rev_t = ts
            self._drop_still_n = 0
            self._still_rev = 2
            self._last_reject = "still_reveal"
            return
        hm, diag = auto_fit_box_grid(fr, w, h)
        slots_cand = [apply_homography(hm, float(c), float(r)) for r in range(ROWS) for c in range(COLS)]
        rf = self._rev_buf[-1]
        changed = sum(1 for sx, sy in slots_cand if _patch_sad(fr, rf, w, h, sx, sy, self._rad_sad) > 35.0)
        if (diag["score"] < 30.0 or diag["hits"] < 16 or diag["dark"] < 20
                or diag["min_p"] < 14.0 or diag.get("min_row_hits", COLS) < 3 or changed < 16):
            self._last_reject = (f"sc={diag['score']} h={diag['hits']} dk={diag['dark']} "
                                 f"minp={diag['min_p']} row={diag.get('min_row_hits')} chg={changed}")
            # 箱子可能仍在弹跳或刚落地一帧：保持 BOX_DROP 继续重试，不提前切回 REVEAL 污染亮牌缓冲
            self._drop_still_n = 0
            if not from_drop:
                self._still_rev = 0
            return

        self._h_box = hm
        self._slots_xy = slots_cand
        fl_r, fl_g, fl_b = [], [], []
        for r in range(ROWS - 1):
            for c in range(COLS - 1):
                mx, my = apply_homography(hm, c + 0.5, r + 0.5)
                ix = max(0, min(w - 1, int(mx)))
                iy = max(0, min(h - 1, int(my)))
                p = (iy * w + ix) * 3
                fl_r.append(rf[p])
                fl_g.append(rf[p + 1])
                fl_b.append(rf[p + 2])
        fl_r.sort()
        fl_g.sort()
        fl_b.sort()
        mid = len(fl_r) // 2
        self._floor_rgb = (fl_r[mid], fl_g[mid], fl_b[mid])

        self.init_board, _ = classify_reveal(hm, self._rev_buf, w, h)
        self.board = list(self.init_board)
        self._f_ref = fr
        self._base_e = [_patch_warm(fr, w, h, sx, sy, self._floor_rgb, self._rad_warm) for sx, sy in slots_cand]
        self._edges = _build_edges(hm)
        self._in_round = False
        self._round_buf = []
        self._round_ts = []
        self._still_n = 0
        self._last_round_t = ts
        self.state = "SHUFFLE"
        self.log(f"神秘洗牌：箱子已落定（拟合分 {diag['score']}，命中 {diag['hits']}/24，暗缝 {diag['dark']}，"
                 f"亮牌 {len(self._rev_buf)} 帧），开始追踪 7 轮洗牌")

    def _step_shuffle(self, fr: bytes | memoryview, ts: float) -> None:
        w, h = self.w, self.h
        moved_cnt = sum(1 for sx, sy in self._slots_xy
                        if _patch_sad(fr, self._f_ref, w, h, sx, sy, self._rad_sad) > 48.0)
        if not self._in_round:
            if moved_cnt >= 6:
                self._in_round = True
                self._still_n = 0
                self._still_t = 0.0
                self._round_buf = [self._prev_fr, fr]
                self._round_ts = [ts - 0.033, ts]
            elif ts - self._last_round_t > SHUFFLE_QUIET_SEC:
                if self.round_num >= 1:
                    self.partial = True
                    self.state = "DONE"
                    self.done_at = ts
                    self.log(f"神秘洗牌：连续静默超时，按已追踪的 {self.round_num}/{TOTAL_ROUNDS} 轮输出棋盘")
                else:
                    self._fail("箱子落定后超时未见洗牌动作", ts)
            return

        self._round_buf.append(fr)
        self._round_ts.append(ts)
        if moved_cnt <= 3:
            if self._still_n == 0:
                self._still_t = ts
            self._still_n += 1
        else:
            self._still_n = 0

        if self._still_n >= 2 and (ts - self._still_t) >= 0.10:
            self._solve_round(ts)
        elif (ts - self._round_ts[0]) > 4.0:
            # 单轮不会超过 4 秒，防卡死强制结算
            self._solve_round(ts)

    def _solve_round(self, ts: float) -> None:
        w, h = self.w, self.h
        rbuf = self._round_buf
        n_f = len(rbuf)
        f_init = rbuf[0]
        self.round_num += 1

        slot_occ = [[_patch_warm(rb, w, h, sx, sy, self._floor_rgb, self._rad_warm) / max(1.0, self._base_e[i])
                     for rb in rbuf] for i, (sx, sy) in enumerate(self._slots_xy)]
        slot_sad = [[_patch_sad(rb, f_init, w, h, sx, sy, self._rad_sad)
                     for rb in rbuf] for sx, sy in self._slots_xy]
        act_ks = [k for k in range(n_f)
                  if sum(1 for i in range(CELLS) if slot_sad[i][k] > 45.0 or slot_occ[i][k] < 0.60) >= 6]
        k_start = act_ks[0] if act_ks else 0
        k_end = act_ks[-1] if act_ks else n_f - 1
        span = max(1, k_end - k_start)

        stay_w = [0.0] * CELLS
        slot_vac = [0.0] * CELLS
        for i in range(CELLS):
            ms = sorted(slot_sad[i][k_start:k_end + 1])
            mo = sorted(slot_occ[i][k_start:k_end + 1])
            p80 = ms[int(0.80 * (len(ms) - 1))]
            p20 = mo[int(0.20 * (len(mo) - 1))]
            slot_vac[i] = sum(1 for k in range(k_start, k_end + 1)
                              if slot_sad[i][k] > 45.0 or slot_occ[i][k] < 0.60) / (span + 1)
            stay_w[i] = 4.0 * (1.0 - slot_vac[i]) + 2.0 * min(1.0, p20) - 0.045 * p80

        dur = max(0.05, self._round_ts[-1] - self._round_ts[0])
        round_fps = (n_f - 1) / dur
        win = 2 if round_fps >= 22.0 else 1

        edge_w: dict[tuple[int, int], float] = {}
        for i, j, d, pts in self._edges:
            move_pen = ((16.0 * (0.25 - slot_vac[i]) if slot_vac[i] < 0.25 else 0.0)
                        + (16.0 * (0.25 - slot_vac[j]) if slot_vac[j] < 0.25 else 0.0))
            t_scale = 0.72 if d < 1.2 else 1.0
            total_sc = 0.0
            norm = 0.5 * (self._base_e[i] + self._base_e[j])
            for frac, coord_list in pts:
                t1 = k_start + int(round(span * frac * t_scale))
                t2 = k_start + int(round(span * (1.0 - frac) * t_scale))
                best_t = 0.0
                for tc in (t1, t2):
                    for dk in range(-win, win + 1):
                        kk = max(0, min(n_f - 1, tc + dk))
                        rb = rbuf[kk]
                        v_here = max(_patch_warm(rb, w, h, x, y, self._floor_rgb, self._rad_warm) for x, y in coord_list)
                        v_init = min(_patch_warm(f_init, w, h, x, y, self._floor_rgb, self._rad_warm) for x, y in coord_list)
                        gain = max(0.0, v_here - 0.55 * v_init)
                        if gain > best_t:
                            best_t = gain
                total_sc += best_t / max(1.0, norm)
            sync_pen = abs(slot_vac[i] - slot_vac[j]) * 2.0
            mv = 0.5 * (slot_vac[i] + slot_vac[j])
            dur_b = 0.5 if ((d > 1.2 and mv > 0.65) or (d < 1.2 and mv < 0.68)) else 0.0
            edge_w[(i, j)] = total_sc + dur_b - sync_pen - move_pen

        _, (pairs, _) = solve_joint(stay_w, edge_w)
        assert self.board is not None
        nxt = list(self.board)
        for u, v in pairs:
            nxt[u], nxt[v] = self.board[v], self.board[u]
        self.board = nxt
        self._f_ref = rbuf[-1]
        self._base_e = [_patch_warm(self._f_ref, w, h, sx, sy, self._floor_rgb, self._rad_warm)
                        for sx, sy in self._slots_xy]
        self._in_round = False
        self._round_buf = []
        self._round_ts = []
        self._still_n = 0
        self._last_round_t = ts

        if self.round_num >= TOTAL_ROUNDS:
            self.state = "DONE"
            self.done_at = ts
            self.log("神秘洗牌：7/7 轮洗牌追踪完成，已生成 4×6 棋盘")

    def _fail(self, reason: str, ts: float, log_detail: str = "") -> None:
        self.state = "FAILED"
        self.error = reason
        self.done_at = ts
        self.log(f"神秘洗牌：{reason}{log_detail}")

    def status_text(self) -> str:
        if self.state == "REVEAL":
            return f"亮牌采集中（{len(self._rev_buf)} 帧）…"
        if self.state == "BOX_DROP":
            return "箱子落定，拟合 4×6 棋盘…"
        if self.state == "SHUFFLE":
            return f"追踪洗牌中 {self.round_num}/{TOTAL_ROUNDS}…"
        if self.state == "DONE":
            return "洗牌完成（部分轮次）" if self.partial else "洗牌完成 7/7 ✓"
        if self.state == "FAILED":
            return self.error or "追踪中断"
        return "待命"


# ---------------------------------------------------------------- 后台监听与实时采集线程

@dataclass(frozen=True)
class ShuffleSnapshot:
    """线程安全的只读快照，供悬浮窗面板与 4×6 棋盘消费。"""
    state: str                 # IDLE / REVEAL / BOX_DROP / SHUFFLE / DONE / FAILED
    round_num: int
    total_rounds: int
    rev_frames: int
    board: tuple[str, ...] | None
    init_board: tuple[str, ...] | None
    message: str
    error: str | None
    partial: bool
    auto_triggered: bool
    board_seq: int             # 每次生成新棋盘结果 +1，驱动棋盘自动弹出
    seq: int                   # 每次状态变化 +1


class ShuffleWatcher:
    """后台线程：空闲时可选轻量轮询检测亮牌，激活时以 ~30 FPS 连续采样并驱动 ShuffleTracker。"""

    def __init__(self, log=print, grab_frame=None, foreground=None, clock=time.monotonic) -> None:
        self.log = log
        self._clock = clock
        self._foreground = foreground or self._dota_rect
        self._grabber = screencap.ScaledGrabber() if grab_frame is None else None
        self._grab_frame = grab_frame or self._default_grab
        self._dota_hwnd = None
        self._dota_at = 0.0

        self.auto_enabled = True
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._err_logged = False

        self._active = False
        self._tracker: ShuffleTracker | None = None
        self._last_board: tuple[str, ...] | None = None
        self._last_init: tuple[str, ...] | None = None
        self._last_partial = False
        self._last_auto = False
        self._state = "IDLE"
        self._round = 0
        self._rev_frames = 0
        self._message = "待命"
        self._error: str | None = None
        self._board_seq = 0
        self._seq = 0

        self._cooldown_until = 0.0
        self._auto_first: tuple[int, int, bytes, float] | None = None
        self._miss_rect_since: float | None = None

    # ---- 外部线程调用 ----
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="shuffle-watch", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        if self._grabber is not None and (self._thread is None or not self._thread.is_alive()):
            self._grabber.close()

    def start_manual(self) -> bool:
        """手动一键开始追踪（在亮牌阶段按快捷键或点面板按钮）。"""
        with self._lock:
            self._active = True
            self._tracker = None
            self._auto_first = None
            self._miss_rect_since = None
            self._state = "REVEAL"
            self._round = 0
            self._rev_frames = 0
            self._message = "等待亮牌画面…"
            self._error = None
            self._last_auto = False
            self._seq += 1
        self.log("神秘洗牌：手动启动追踪，正在等待亮牌 / 箱子落定")
        self._wake.set()
        return True

    def cancel(self) -> None:
        """取消进行中的追踪（保留上一次已完成棋盘供查看）。"""
        with self._lock:
            was_active = self._active
            self._active = False
            self._tracker = None
            self._auto_first = None
            self._miss_rect_since = None
            self._state = "DONE" if self._last_board else "IDLE"
            self._round = TOTAL_ROUNDS if self._last_board else 0
            self._message = "已取消" if was_active else self._message
            self._error = None
            self._seq += 1
        if was_active:
            self.log("神秘洗牌：已手动停止追踪")
        self._wake.set()

    def clear_board(self) -> None:
        """清空上次结果。"""
        with self._lock:
            self._last_board = None
            self._last_init = None
            self._last_partial = False
            if not self._active:
                self._state = "IDLE"
                self._round = 0
                self._message = "待命"
                self._error = None
            self._seq += 1

    def is_tracking(self) -> bool:
        with self._lock:
            return self._active

    def snapshot(self) -> ShuffleSnapshot:
        with self._lock:
            return ShuffleSnapshot(
                state=self._state,
                round_num=self._round,
                total_rounds=TOTAL_ROUNDS,
                rev_frames=self._rev_frames,
                board=self._last_board,
                init_board=self._last_init,
                message=self._message,
                error=self._error,
                partial=self._last_partial,
                auto_triggered=self._last_auto,
                board_seq=self._board_seq,
                seq=self._seq,
            )

    # ---- 后台线程 ----
    def _dota_rect(self) -> tuple[int, int, int, int] | None:
        kind = overlay.foreground_kind()
        now = self._clock()
        if kind == "dota":
            self._dota_hwnd, self._dota_at = overlay.foreground_window(), now
            hwnd = self._dota_hwnd
        elif kind in ("self", "none") and self._dota_hwnd and now - self._dota_at <= FOCUS_GRACE_SEC:
            hwnd = self._dota_hwnd
        else:
            hwnd = None
        return screencap.client_rect(hwnd) if hwnd else None

    def _default_grab(self, rect: tuple[int, int, int, int]) -> tuple[int, int, bytes] | None:
        return self._grabber.grab_rgb(rect, TARGET_W, TARGET_H) if self._grabber is not None else None

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                self._wake.clear()
                try:
                    delay = self.step()
                except Exception as e:  # noqa: BLE001 - 读屏出错不能拖垮助手
                    if not self._err_logged:
                        self._err_logged = True
                        self.log(f"神秘洗牌读屏出错（之后不再提示）：{e!r}")
                    with self._lock:
                        self._active = False
                        self._tracker = None
                        self._state = "FAILED"
                        self._error = "读屏异常"
                        self._message = "读屏异常"
                        self._seq += 1
                    delay = 3.0
                if delay > 0:
                    self._wake.wait(delay)
        finally:
            if self._grabber is not None:
                self._grabber.close()

    def step(self) -> float:
        """执行一次单步逻辑（空闲被动检测或激活态高频喂帧），返回距下次执行的等待秒数。"""
        now = self._clock()
        with self._lock:
            active = self._active
            tracker = self._tracker
        rect = self._foreground()

        if active:
            t0 = self._clock()
            if not screencap.usable(rect):
                if self._miss_rect_since is None:
                    self._miss_rect_since = now
                elif now - self._miss_rect_since > 4.0:
                    self._finish_failed("游戏窗口不可见，已停止追踪", now)
                return 0.1
            self._miss_rect_since = None
            grabbed = self._grab_frame(tuple(rect))
            if grabbed is None:
                return 0.05
            w, h, fr = grabbed
            with self._lock:
                if not self._active:
                    return AUTO_POLL_INTERVAL
                if self._tracker is None or (self._tracker.w, self._tracker.h) != (w, h):
                    self._tracker = ShuffleTracker(w, h, auto_triggered=self._last_auto, log=self.log)
                tracker = self._tracker
            st = tracker.feed(fr, now)
            self._sync_from_tracker(tracker, now)
            if st in ("DONE", "FAILED"):
                return AUTO_POLL_INTERVAL
            elapsed = self._clock() - t0
            return max(0.002, (1.0 / ACTIVE_FPS) - elapsed)

        # 空闲态：可选被动自动检测亮牌画面
        if not self.auto_enabled or now < self._cooldown_until or not screencap.usable(rect):
            self._auto_first = None
            return AUTO_POLL_INTERVAL
        grabbed = self._grab_frame(tuple(rect))
        if grabbed is None:
            self._auto_first = None
            return AUTO_POLL_INTERVAL
        w, h, fr = grabbed
        ok, diag = detect_reveal_screen(fr, w, h)
        if not ok:
            self._auto_first = None
            return AUTO_POLL_DARK_INTERVAL if diag.get("med_lum", 999) <= 155 else AUTO_POLL_INTERVAL
        if self._auto_first is None or self._auto_first[:2] != (w, h) or (now - self._auto_first[3]) > 2.0:
            self._auto_first = (w, h, fr, now)
            return AUTO_CONFIRM_DELAY
        # 二次确认通过：连中两帧亮牌，自动进入追踪并预置这两帧！
        _, _, fr0, ts0 = self._auto_first
        self._auto_first = None
        tr = ShuffleTracker(w, h, auto_triggered=True, log=self.log)
        tr.seed_reveal(fr0, ts0)
        tr.feed(fr, now)
        with self._lock:
            if not self._active:
                self._active = True
                self._tracker = tr
                self._last_auto = True
                self._miss_rect_since = None
                self._sync_locked(tr, now)
        self.log(f"神秘洗牌：自动检测到亮牌画面（得分 {diag['score']}，命中 {diag['hits']}/24，"
                 f"暗缝 {diag['dark']}，纵暗 {diag.get('v_dark', 0)}，箱壁差 {diag.get('wall_dl', 0.0)}），开始追踪")
        return 1.0 / ACTIVE_FPS

    def _sync_from_tracker(self, tr: ShuffleTracker, now: float) -> None:
        with self._lock:
            self._sync_locked(tr, now)

    def _sync_locked(self, tr: ShuffleTracker, now: float) -> None:
        changed = (self._state != tr.state or self._round != tr.round_num
                   or self._rev_frames != len(tr._rev_buf) or self._message != tr.status_text())
        self._state = tr.state
        self._round = tr.round_num
        self._rev_frames = len(tr._rev_buf)
        self._message = tr.status_text()
        self._error = tr.error
        if tr.state == "DONE":
            self._active = False
            self._tracker = None
            self._cooldown_until = now + AUTO_COOLDOWN_SEC
            if tr.board is not None:
                self._last_board = tuple(tr.board)
                self._last_init = tuple(tr.init_board) if tr.init_board else None
                self._last_partial = tr.partial
                self._board_seq += 1
            changed = True
        elif tr.state == "FAILED":
            self._active = False
            self._tracker = None
            self._cooldown_until = now + 5.0
            changed = True
        if changed:
            self._seq += 1

    def _finish_failed(self, reason: str, now: float) -> None:
        with self._lock:
            self._active = False
            self._tracker = None
            self._state = "FAILED"
            self._error = reason
            self._message = reason
            self._cooldown_until = now + 5.0
            self._seq += 1
        self.log(f"神秘洗牌：{reason}")
