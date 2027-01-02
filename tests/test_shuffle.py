"""「神秘洗牌」纯视觉追踪引擎、后台监听与 4×6 迷你棋盘浮窗的离线回归测试。

全部核心用例使用纯合成透视帧（不依赖外部录像、无本机路径），同时保留环境变量
MIDWAY_SHUFFLE_RGB 可选钩子用于在开发机上直接复核实机录制的 426×240 RGB24 帧序列。
"""
from __future__ import annotations

import math
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from midway import config, floater, hotkeys, overlay, screencap, shuffle

W, H = 426, 240
CORNERS_UV = ((0.0, 0.0), (5.0, 0.0), (0.0, 3.0), (5.0, 3.0))
# 1. 拉远镜头（如观战/录像）箱顶四角坐标
SYN_DST = ((130.0, 48.0), (296.0, 48.0), (97.0, 144.0), (329.0, 144.0))
SYN_H = shuffle.solve_homography(CORNERS_UV, SYN_DST)
SYN_FLOOR_KY = 0.40
# 2. 标准实机镜头（第 0 行箱顶在 ~0.123*H，与地面亮垫存在明显 3D 横向透视视差）
STD_BOX_DST = ((120.5, 29.5), (305.5, 29.5), (81.0, 130.5), (345.0, 130.5))
STD_BOX_H = shuffle.solve_homography(CORNERS_UV, STD_BOX_DST)
STD_REV_DST = ((127.5, 45.5), (298.5, 45.5), (94.5, 140.5), (331.5, 140.5))
STD_REV_H = shuffle.solve_homography(CORNERS_UV, STD_REV_DST)

SYN_INIT = (
    "BIG", "BIG", "SML", "BIG", "SML", "BIG",
    "BIG", "BIG", "TOM", "SML", "TOM", "SML",
    "BIG", "BIG", "BIG", "TOM", "SML", "HRT",
    "BIG", "BIG", "BIG", "SML", "SML", "TOM",
)
# 7 轮合法 8-邻域两两交换（3 轮慢洗 + 4 轮快洗，每轮 10 对交换 + 4 个静止，含正交与对角）
SYN_ROUNDS = (
    ((0, 1), (2, 8), (3, 4), (5, 11), (6, 12), (7, 13), (9, 10), (14, 15), (16, 23), (18, 19)),
    ((0, 6), (1, 2), (3, 9), (4, 5), (7, 8), (10, 16), (12, 18), (13, 19), (14, 21), (17, 23)),
    ((1, 7), (2, 3), (4, 10), (5, 11), (6, 13), (8, 9), (12, 18), (14, 15), (16, 22), (19, 20)),
    ((0, 7), (1, 2), (3, 4), (5, 10), (6, 12), (8, 14), (9, 15), (11, 17), (18, 19), (21, 22)),
    ((0, 1), (2, 8), (3, 9), (4, 11), (6, 7), (10, 16), (12, 13), (14, 20), (15, 22), (17, 23)),
    ((0, 6), (1, 8), (2, 3), (4, 5), (7, 13), (9, 10), (11, 16), (12, 19), (14, 15), (20, 21)),
    ((0, 1), (2, 9), (3, 4), (5, 11), (6, 12), (7, 8), (10, 17), (13, 14), (15, 21), (18, 19)),
)


def _apply_rounds(board: tuple[str, ...], rounds) -> tuple[str, ...]:
    cur = list(board)
    for pairs in rounds:
        nxt = list(cur)
        for u, v in pairs:
            nxt[u], nxt[v] = cur[v], cur[u]
        cur = nxt
    return tuple(cur)


SYN_FINAL = _apply_rounds(SYN_INIT, SYN_ROUNDS)


def _fill_rect(buf: bytearray, w: int, h: int, cx: float, cy: float, rx: int, ry: int, rgb: tuple[int, int, int]) -> None:
    r, g, b = rgb
    x0 = max(0, int(round(cx)) - rx)
    x1 = min(w, int(round(cx)) + rx + 1)
    y0 = max(0, int(round(cy)) - ry)
    y1 = min(h, int(round(cy)) + ry + 1)
    for y in range(y0, y1):
        row = y * w * 3
        for x in range(x0, x1):
            p = row + x * 3
            buf[p], buf[p + 1], buf[p + 2] = r, g, b


def _fill_disk(buf: bytearray, w: int, h: int, cx: float, cy: float, rad: float, rgb: tuple[int, int, int]) -> None:
    r, g, b = rgb
    ir = int(math.ceil(rad))
    r2 = rad * rad
    ix, iy = int(round(cx)), int(round(cy))
    for dy in range(-ir, ir + 1):
        y = iy + dy
        if not (0 <= y < h):
            continue
        row = y * w * 3
        for dx in range(-ir, ir + 1):
            x = ix + dx
            if 0 <= x < w and dx * dx + dy * dy <= r2:
                p = row + x * 3
                buf[p], buf[p + 1], buf[p + 2] = r, g, b


def _blank_arena(w: int = W, h: int = H, rgb: tuple[int, int, int] = (12, 16, 10)) -> bytearray:
    buf = bytearray(w * h * 3)
    r, g, b = rgb
    buf[0::3] = bytes([r]) * (w * h)
    buf[1::3] = bytes([g]) * (w * h)
    buf[2::3] = bytes([b]) * (w * h)
    return buf


def _render_reveal(board: tuple[str, ...], hm=SYN_H, w: int = W, h: int = H,
                   banner: bool = False, hp_on_slot: int | None = None,
                   floor_rgb: tuple[int, int, int] = (12, 16, 10),
                   direct_floor_h: bool = False) -> bytes:
    buf = _blank_arena(w, h, rgb=floor_rgb)
    rdx = [shuffle.apply_homography(hm, 1.0, float(r))[0] - shuffle.apply_homography(hm, 0.0, float(r))[0]
           for r in range(shuffle.ROWS)]
    for i, kind in enumerate(board):
        r, c = divmod(i, shuffle.COLS)
        sx, sy = shuffle.apply_homography(hm, float(c), float(r))
        fy = sy if direct_floor_h else (sy + SYN_FLOOR_KY * rdx[r])
        scale = rdx[r] / 40.0
        # 地面木垫（亮暖色方垫，用于 detect_reveal_screen & find_floor_offset）
        _fill_rect(buf, w, h, sx, fy + 2 * scale, max(3, int(round(5 * scale))),
                   max(2, int(round(3 * scale))), (168, 148, 112))
        iy = (sy - 0.04 * rdx[r]) if direct_floor_h else (sy + SYN_FLOOR_KY * rdx[r] * 0.85)
        if kind == "HRT":
            _fill_disk(buf, w, h, sx, iy, max(3.5, 4.8 * scale), (225, 42, 36))
        elif kind == "BIG":
            _fill_disk(buf, w, h, sx, iy, max(3.5, 4.6 * scale), (242, 212, 62))
        elif kind == "SML":
            _fill_disk(buf, w, h, sx, iy, max(1.6, 2.0 * scale), (235, 200, 58))
        elif kind == "TOM":
            # 深蓝封面 + 银灰书页
            _fill_rect(buf, w, h, sx - 1, iy, max(2, int(round(3.5 * scale))),
                       max(2, int(round(3.5 * scale))), (48, 86, 152))
            _fill_rect(buf, w, h, sx + 2, iy - 1, max(1, int(round(1.6 * scale))),
                       max(1, int(round(2.5 * scale))), (125, 148, 178))
    if banner:
        # 模拟亮牌前 2 秒第 0 行上方的纯白/银白横幅提示文字
        for col in (2, 3):
            sx, sy = shuffle.apply_homography(hm, float(col), 0.0)
            iy = (sy - 0.04 * rdx[0]) if direct_floor_h else (sy + SYN_FLOOR_KY * rdx[0] * 0.85)
            _fill_rect(buf, w, h, sx, iy, 6, 4, (232, 232, 228))
    if hp_on_slot is not None:
        r, c = divmod(hp_on_slot, shuffle.COLS)
        sx, sy = shuffle.apply_homography(hm, float(c), float(r))
        iy = (sy - 0.04 * rdx[r]) if direct_floor_h else (sy + SYN_FLOOR_KY * rdx[r] * 0.85)
        # 模拟英雄站到该格上：绿色血条 + 暗青模型盖住属性书
        _fill_rect(buf, w, h, sx, iy - 10, 9, 2, (42, 210, 52))
        _fill_rect(buf, w, h, sx, iy, 6, 6, (50, 58, 62))
    return bytes(buf)


def _render_boxes(positions: list[tuple[float, float]], w: int = W, h: int = H,
                  floor_rgb: tuple[int, int, int] = (12, 16, 10),
                  occlude_idx: int | None = None) -> bytes:
    buf = _blank_arena(w, h, rgb=floor_rgb)
    for idx, (x, y) in enumerate(positions):
        if idx == occlude_idx:
            # 模拟英雄模型与绿血条短暂遮挡单个箱子
            _fill_rect(buf, w, h, x, y - 6, 8, 2, (40, 210, 50))
            _fill_rect(buf, w, h, x, y + 2, 7, 8, (42, 54, 62))
            continue
        # 立体木箱下方暗褐箱身与银灰金属刺（实机下覆盖纵向缝隙使 v_dark 偏低，但非暖金箱顶，不影响箱顶拟合暗缝）
        _fill_rect(buf, w, h, x, y + 11, 6, 6, (62, 54, 58))
        _fill_rect(buf, w, h, x, y + 13, 5, 2, (92, 86, 88))
        # 暖色箱顶（模拟实机 426×240 下的木箱顶盖）
        _fill_rect(buf, w, h, x, y, 6, 6, (182, 142, 72))
        _fill_rect(buf, w, h, x, y - 1, 3, 3, (220, 185, 105))
    return bytes(buf)


def _synthesize_sequence(board: tuple[str, ...], rounds, fps: int = 30,
                         include_spell_flash: bool = True,
                         box_h=SYN_H, rev_h=None,
                         floor_rgb: tuple[int, int, int] = (12, 16, 10),
                         occlude_drop_idx: int | None = None) -> list[tuple[float, bytes]]:
    """生成完整模拟帧序列：亮牌（含横幅与血条遮挡 + 可选技能闪动）→ 箱子落下 → 7 轮洗牌 → 落定。"""
    frames: list[tuple[float, bytes]] = []
    dt = 1.0 / fps
    t = 12.0
    use_rev_h = rev_h is not None
    r_hm = rev_h if use_rev_h else box_h
    # 1. 亮牌 4.5 秒（前 1.2s 带第 0 行横幅，后 1.0s 带 (3,5) 英雄血条遮挡，中间插 0.1s 技能闪动）
    n_rev = int(round(4.5 * fps))
    for k in range(n_rev):
        banner = k < int(1.2 * fps)
        hp_slot = 23 if k > int(3.5 * fps) else None
        fr = _render_reveal(board, hm=r_hm, banner=banner, hp_on_slot=hp_slot,
                            floor_rgb=floor_rgb, direct_floor_h=use_rev_h)
        if include_spell_flash and int(2.0 * fps) <= k < int(2.0 * fps) + 2:
            # 模拟亮牌期英雄放技能造成短暂画面大变化：不应误触发成真箱子落定
            b2 = bytearray(fr)
            _fill_rect(b2, W, H, W * 0.5, H * 0.45, 70, 45, (140, 185, 220))
            fr = bytes(b2)
        frames.append((t, fr))
        t += dt

    slots_xy = [shuffle.apply_homography(box_h, float(c), float(r))
                for r in range(shuffle.ROWS) for c in range(shuffle.COLS)]

    # 2. 箱子落下动画（0.6s 垂直下落）+ 落定静止 0.35s
    n_drop = max(4, int(round(0.6 * fps)))
    for k in range(n_drop):
        frac = (k + 1) / n_drop
        pos = [(sx, sy - (1.0 - frac) * 45.0) for sx, sy in slots_xy]
        frames.append((t, _render_boxes(pos, floor_rgb=floor_rgb)))
        t += dt
    settled = _render_boxes(slots_xy, floor_rgb=floor_rgb, occlude_idx=occlude_drop_idx)
    for _ in range(max(4, int(round(0.35 * fps)))):
        frames.append((t, settled))
        t += dt

    # 3. 7 轮洗牌（前 3 轮慢 0.9s + 停 0.4s，后 4 轮快 0.35s + 停 0.25s）
    settled_clean = _render_boxes(slots_xy, floor_rgb=floor_rgb)
    for r_idx, pairs in enumerate(rounds):
        dur_move = 0.90 if r_idx < 3 else 0.35
        dur_pause = 0.40 if r_idx < 3 else 0.25
        n_move = max(5, int(round(dur_move * fps)))
        moved_map = {}
        for u, v in pairs:
            moved_map[u] = (v, 1.0)
            moved_map[v] = (u, -1.0)
        for k in range(1, n_move):
            frac = k / n_move
            pos = []
            for i in range(shuffle.CELLS):
                if i not in moved_map:
                    pos.append(slots_xy[i])
                else:
                    j, side = moved_map[i]
                    ri, ci = divmod(i, shuffle.COLS)
                    rj, cj = divmod(j, shuffle.COLS)
                    dr, dc = rj - ri, cj - ci
                    d = math.hypot(dc, dr)
                    px, py = -dr / d, dc / d
                    arc = 0.14 * math.sin(math.pi * frac) * side
                    u_pos = ci + dc * frac + arc * px
                    v_pos = ri + dr * frac + arc * py
                    pos.append(shuffle.apply_homography(box_h, u_pos, v_pos))
            frames.append((t, _render_boxes(pos, floor_rgb=floor_rgb)))
            t += dt
        for _ in range(max(3, int(round(dur_pause * fps)))):
            frames.append((t, settled_clean))
            t += dt
    return frames


class GeometryAndScreencapTest(unittest.TestCase):
    def test_homography_roundtrip(self):
        h = shuffle.solve_homography(CORNERS_UV, SYN_DST)
        for (u, v), (ex, ey) in zip(CORNERS_UV, SYN_DST):
            x, y = shuffle.apply_homography(h, u, v)
            self.assertAlmostEqual(x, ex, places=4)
            self.assertAlmostEqual(y, ey, places=4)

    def test_aspect_crop_standard_ultrawide_and_narrow(self):
        self.assertEqual(screencap.aspect_crop((0, 0, 1920, 1080)), (0, 0, 1920, 1080, 426, 240))
        self.assertEqual(screencap.aspect_crop((100, 50, 2560, 1440)), (100, 50, 2560, 1440, 426, 240))
        # 21:9 带鱼屏：居中裁出 16:9 区域
        sx, sy, sw, sh, dw, dh = screencap.aspect_crop((0, 0, 3440, 1440))
        self.assertEqual((sy, sh, dw, dh), (0, 1440, 426, 240))
        self.assertEqual(sw, 2556)
        self.assertEqual(sx, (3440 - 2556) // 2)
        # 16:10 偏窄屏：保留全宽、按高度算目标宽
        self.assertEqual(screencap.aspect_crop((0, 0, 1920, 1200)), (0, 0, 1920, 1200, 384, 240))

    @unittest.skipUnless(screencap.IS_WIN, "只在 Windows 上测试 GDI StretchBlt 缩放截屏")
    def test_scaled_grabber_returns_rgb24_and_closes_cleanly(self):
        g = screencap.ScaledGrabber()
        try:
            got = g.grab_rgb((0, 0, 640, 360), 426, 240)
            self.assertIsNotNone(got)
            w, h, buf = got
            self.assertEqual((w, h, len(buf)), (426, 240, 426 * 240 * 3))
        finally:
            g.close()
        self.assertIsNone(g._mem)


class VisionOperatorsTest(unittest.TestCase):
    def test_detect_reveal_positive_and_negatives(self):
        rev = _render_reveal(SYN_INIT)
        ok, diag = shuffle.detect_reveal_screen(rev, W, H)
        self.assertTrue(ok, diag)
        self.assertGreater(diag["score"], 30.0)
        self.assertGreaterEqual(diag["hits"], 19)
        self.assertGreaterEqual(diag["dark"], 26)
        self.assertGreaterEqual(diag["v_dark"], 12)

        # 标准实机镜头（第 0 行在 0.19*H，含高画质偏亮雾效地板 med_lum ≈ 96）必须稳定检出
        rev_std = _render_reveal(SYN_INIT, hm=STD_REV_H, floor_rgb=(30, 36, 30), direct_floor_h=True)
        ok_std, diag_std = shuffle.detect_reveal_screen(rev_std, W, H)
        self.assertTrue(ok_std, diag_std)
        self.assertGreaterEqual(diag_std["hits"], 22)
        self.assertGreaterEqual(diag_std["v_dark"], 14)

        # 16:10 画面（384×240）同样检出
        w10, h10 = 384, 240
        hm10 = shuffle.solve_homography(
            CORNERS_UV,
            ((w10 * 0.5 - 83.0, 48.0), (w10 * 0.5 + 83.0, 48.0),
             (w10 * 0.5 - 116.0, 144.0), (w10 * 0.5 + 116.0, 144.0)),
        )
        ok10, diag10 = shuffle.detect_reveal_screen(_render_reveal(SYN_INIT, hm=hm10, w=w10, h=h10), w10, h10)
        self.assertTrue(ok10, diag10)

        # 负样本：亮色背景、全暗空场、拉远/标准实机箱子落定态（立体箱身填满纵向缝隙，绝不误判为亮牌）
        self.assertFalse(shuffle.detect_reveal_screen(bytes(_blank_arena(rgb=(120, 110, 95))), W, H)[0])
        self.assertFalse(shuffle.detect_reveal_screen(bytes(_blank_arena()), W, H)[0])
        # 高对比度立体木箱（即使纵暗缝 v_dark 偏高）也必须被 3D 箱壁特征排斥，绝不误判为亮牌
        for hm_b in (SYN_H, STD_BOX_H):
            slots_xy = [shuffle.apply_homography(hm_b, float(c), float(r))
                        for r in range(shuffle.ROWS) for c in range(shuffle.COLS)]
            box_fr = _render_boxes(slots_xy)
            self.assertFalse(shuffle.detect_reveal_screen(box_fr, W, H)[0])
            # 模拟 4K 高对比度/亮雾效木箱画面
            lut_hi = bytes(max(0, min(255, int((i - 40) * 1.35 + 30))) for i in range(256))
            self.assertFalse(shuffle.detect_reveal_screen(bytes(lut_hi[b] for b in box_fr), W, H)[0])

    def test_auto_fit_box_grid_accuracy(self):
        # 拉远镜头、标准实机镜头（含单格英雄遮挡与高亮度 4K 雾效地板）均必须精确命中 24 格
        for hm_b, occ, fl in ((SYN_H, None, (12, 16, 10)),
                              (STD_BOX_H, None, (12, 16, 10)),
                              (STD_BOX_H, 10, (48, 54, 48))):
            slots_xy = [shuffle.apply_homography(hm_b, float(c), float(r))
                        for r in range(shuffle.ROWS) for c in range(shuffle.COLS)]
            hm, diag = shuffle.auto_fit_box_grid(_render_boxes(slots_xy, floor_rgb=fl, occlude_idx=occ), W, H)
            self.assertGreater(diag["score"], 35.0, diag)
            self.assertGreaterEqual(diag["hits"], 23 if occ is not None else 24, diag)
            self.assertGreaterEqual(diag["min_p"], 14.0, diag)
            self.assertGreaterEqual(diag["min_row_hits"], 5, diag)
            for i, (ex, ey) in enumerate(slots_xy):
                r, c = divmod(i, shuffle.COLS)
                x, y = shuffle.apply_homography(hm, float(c), float(r))
                # 箱顶半宽约 6px，拟合中心须稳定落在箱顶内部
                self.assertLess(math.hypot(x - ex, y - ey), 4.5, f"slot {(r, c)}")

    def test_classify_reveal_handles_banner_hp_bar_and_pre_pan_frame(self):
        # 混入移镜旧帧 + 早期横幅帧 + 正常帧 + 晚段英雄血条遮挡帧
        pre_pan = bytes(_blank_arena(rgb=(95, 88, 72)))
        frs = [
            pre_pan,
            _render_reveal(SYN_INIT, banner=True),
            _render_reveal(SYN_INIT, banner=True),
            _render_reveal(SYN_INIT),
            _render_reveal(SYN_INIT),
            _render_reveal(SYN_INIT, hp_on_slot=23),
            _render_reveal(SYN_INIT, hp_on_slot=23),
        ]
        labels, _ = shuffle.classify_reveal(SYN_H, frs, W, H)
        self.assertEqual(tuple(labels), SYN_INIT)

    def test_solve_joint_exact_and_node_budget_fallback(self):
        # 构造已知 10 对 + 4 静止的最优匹配
        pairs = SYN_ROUNDS[0]
        moved = {u for p in pairs for u in p}
        stay_w = [5.0 if i not in moved else -3.0 for i in range(shuffle.CELLS)]
        edge_w = {}
        for i in range(shuffle.CELLS):
            ri, ci = divmod(i, shuffle.COLS)
            for j in range(i + 1, shuffle.CELLS):
                rj, cj = divmod(j, shuffle.COLS)
                if abs(rj - ri) <= 1 and abs(cj - ci) <= 1:
                    edge_w[(i, j)] = 10.0 if (i, j) in pairs or (j, i) in pairs else -4.0
        _, (got_pairs, got_stay) = shuffle.solve_joint(stay_w, edge_w)
        self.assertEqual({tuple(sorted(p)) for p in got_pairs}, {tuple(sorted(p)) for p in pairs})
        self.assertEqual(set(got_stay), set(range(shuffle.CELLS)) - moved)

        # 极端全等噪声权重 + 极小节点预算：必须走贪心兜底并在毫秒内返回合法不重叠匹配
        flat_stay = [0.0] * shuffle.CELLS
        flat_edge = {k: 1.0 for k in edge_w}
        _, (gp, gs) = shuffle.solve_joint(flat_stay, flat_edge, max_nodes=10)
        seen = [u for p in gp for u in p] + list(gs)
        self.assertEqual(len(seen), shuffle.CELLS)
        self.assertEqual(len(set(seen)), shuffle.CELLS)


class TrackerAndWatcherTest(unittest.TestCase):
    def test_end_to_end_synthetic_30fps_and_15fps(self):
        # 同时验证拉远镜头与标准实机镜头（含 3D 视差、偏亮雾效地板、箱落时单格英雄遮挡与进场移镜前置帧）
        cases = (
            ("zoomed_out", SYN_H, None, (12, 16, 10), None),
            ("std_live_parallax", STD_BOX_H, STD_REV_H, (28, 34, 28), 10),
        )
        for name, box_h, rev_h, floor_rgb, occ in cases:
            for fps in (30, 15):
                seq = _synthesize_sequence(
                    SYN_INIT, SYN_ROUNDS, fps=fps, include_spell_flash=True,
                    box_h=box_h, rev_h=rev_h, floor_rgb=floor_rgb, occlude_drop_idx=occ,
                )
                # 进场前插入 2 帧移镜旧画面，验证提前按快捷键也不会把亮牌垫误当成落定箱子
                pre_pan = bytes(_blank_arena(rgb=(75, 72, 66)))
                seq = [(11.5, pre_pan), (11.6, pre_pan)] + seq
                tr = shuffle.ShuffleTracker(W, H)
                for ts, fr in seq:
                    if tr.feed(fr, ts) == "DONE":
                        break
                self.assertEqual(tr.state, "DONE", f"{name} fps={fps} err={tr.error}")
                self.assertEqual(tr.round_num, 7, name)
                self.assertFalse(tr.partial, name)
                self.assertEqual(tuple(tr.init_board), SYN_INIT, f"{name} init mismatch @{fps}fps")
                self.assertEqual(tuple(tr.board), SYN_FINAL, f"{name} final mismatch @{fps}fps")

    def test_drop_lag_spike_recovery_and_non_poisoned_reveal_buffer(self):
        # 模拟箱子下落整整 0.6s 期间完全卡顿掉帧（跳过下落动画，直接出现落定箱子）：仍应通过差异兜底确认并跑通 24/24
        seq = _synthesize_sequence(
            SYN_INIT, SYN_ROUNDS, fps=15, include_spell_flash=False,
            box_h=STD_BOX_H, rev_h=STD_REV_H, floor_rgb=(32, 38, 32),
        )
        # 丢弃 t=16.45..17.12s 的下落动画帧，只保留亮牌帧 + 落定后及 7 轮洗牌帧
        gapped = [(ts, fr) for ts, fr in seq if ts < 16.45 or ts >= 17.12]
        tr = shuffle.ShuffleTracker(W, H)
        for ts, fr in gapped:
            if tr.feed(fr, ts) == "DONE":
                break
        self.assertEqual(tr.state, "DONE", tr.error)
        self.assertEqual(tr.round_num, 7)
        self.assertEqual(tuple(tr.init_board), SYN_INIT)
        self.assertEqual(tuple(tr.board), SYN_FINAL)

    def test_reveal_timeout_and_partial_shuffle_timeout(self):
        blank = bytes(_blank_arena())
        tr = shuffle.ShuffleTracker(W, H)
        tr.feed(blank, 0.0)
        tr.feed(blank, 1.0)
        self.assertEqual(tr.state, "REVEAL")
        tr.feed(blank, shuffle.REVEAL_TIMEOUT_SEC + 2.0)
        self.assertEqual(tr.state, "FAILED")
        self.assertTrue(tr.error)

        # 仅完成 2 轮洗牌后静默超时：返回 partial=True 的 DONE
        seq = _synthesize_sequence(SYN_INIT, SYN_ROUNDS[:2], fps=20, include_spell_flash=False)
        tr2 = shuffle.ShuffleTracker(W, H)
        last_ts, last_fr = seq[-1]
        for ts, fr in seq:
            tr2.feed(fr, ts)
        self.assertEqual(tr2.state, "SHUFFLE")
        self.assertEqual(tr2.round_num, 2)
        tr2.feed(last_fr, last_ts + shuffle.SHUFFLE_QUIET_SEC + 1.0)
        self.assertEqual(tr2.state, "DONE")
        self.assertTrue(tr2.partial)
        self.assertEqual(tuple(tr2.board), _apply_rounds(SYN_INIT, SYN_ROUNDS[:2]))

    def test_watcher_passive_auto_detect_requires_two_frames_and_tracks(self):
        seq = _synthesize_sequence(SYN_INIT, SYN_ROUNDS, fps=15, include_spell_flash=False)
        dark = bytes(_blank_arena())
        rev0 = seq[0][1]

        # 1. 单帧闪现亮牌 + 下一帧变暗：绝不误触发
        now = [0.0]
        frames_iter = iter([(W, H, rev0), (W, H, dark)])
        w = shuffle.ShuffleWatcher(log=lambda *a: None, grab_frame=lambda r: next(frames_iter),
                                   foreground=lambda: (0, 0, 1920, 1080), clock=lambda: now[0])
        d1 = w.step()
        self.assertAlmostEqual(d1, shuffle.AUTO_CONFIRM_DELAY)
        self.assertFalse(w.is_tracking())
        now[0] += d1
        d2 = w.step()
        # 暗地板场景返回加密轮询间隔 AUTO_POLL_DARK_INTERVAL，缩短进入亮牌的检测延迟
        self.assertAlmostEqual(d2, shuffle.AUTO_POLL_DARK_INTERVAL)
        self.assertFalse(w.is_tracking())

        # 2. 连续命中 2 帧亮牌（标准实机镜头 + 雾效地板）：自动启动并跑完 7 轮 24/24
        seq_std = _synthesize_sequence(
            SYN_INIT, SYN_ROUNDS, fps=15, include_spell_flash=False,
            box_h=STD_BOX_H, rev_h=STD_REV_H, floor_rgb=(28, 34, 28),
        )
        idx = [0]
        now2 = [seq_std[0][0]]

        def grab(_rect):
            while idx[0] + 1 < len(seq_std) and seq_std[idx[0] + 1][0] <= now2[0] + 1e-6:
                idx[0] += 1
            return W, H, seq_std[idx[0]][1]

        w2 = shuffle.ShuffleWatcher(log=lambda *a: None, grab_frame=grab,
                                    foreground=lambda: (0, 0, 1920, 1080), clock=lambda: now2[0])
        for _ in range(600):
            d = w2.step()
            snap = w2.snapshot()
            if snap.state == "DONE":
                break
            now2[0] += min(d, 1.0 / 15.0) if w2.is_tracking() else d
        snap = w2.snapshot()
        self.assertEqual(snap.state, "DONE")
        self.assertTrue(snap.auto_triggered)
        self.assertEqual(snap.board_seq, 1)
        self.assertEqual(snap.board, SYN_FINAL)

        # 3. 冷却期内不会重复自动触发
        now2[0] += 1.0
        w2.step()
        self.assertFalse(w2.is_tracking())

    def test_watcher_manual_start_and_cancel(self):
        dark = bytes(_blank_arena())
        w = shuffle.ShuffleWatcher(log=lambda *a: None, grab_frame=lambda r: (W, H, dark),
                                   foreground=lambda: (0, 0, 1920, 1080), clock=lambda: 10.0)
        w.auto_enabled = False
        w.start_manual()
        self.assertTrue(w.is_tracking())
        self.assertEqual(w.snapshot().state, "REVEAL")
        w.cancel()
        self.assertFalse(w.is_tracking())
        self.assertEqual(w.snapshot().state, "IDLE")


class ShuffleBoardUITest(unittest.TestCase):
    """独立置顶 4×6 迷你棋盘浮窗、面板「洗牌追踪」入口与 Ctrl+Alt+F8 快捷键集成测试。"""

    def make(self, with_watcher: bool = True):
        import tkinter as tk
        cfg = {"floater": {"float_scale": 1.0, "float_opacity": 1.0, "shuffle_auto": True}}
        sw = shuffle.ShuffleWatcher(log=lambda *a: None, grab_frame=lambda r: None,
                                    foreground=lambda: None) if with_watcher else None
        app = SimpleNamespace(
            cfg=cfg, version=1, icons=None, shop_watch=None, shuffle_watch=sw,
            cat=SimpleNamespace(items={}, cn=lambda n: n, price=lambda n: 0, shop_only=lambda n: False, meta=None),
            advice=lambda: {"status": {"mode": "gsi", "connected": True, "notes": []},
                            "hero": None, "gold": 500, "watch": [], "craftable": [],
                            "ready": [], "near": [], "shopping": [], "settings": {}},
        )
        try:
            fl = floater.Floater(app, open_details=lambda: None, cfg=cfg, use_hotkeys=False, log=lambda *a: None)
        except tk.TclError as e:
            self.skipTest(f"没有可用的 Tk 显示：{e}")
        self.addCleanup(fl.root.destroy)
        fl.refresh(force=True)
        fl.toggle()
        fl.root.update()
        return app, fl

    def test_board_renders_24_cells_highlight_click_and_reset(self):
        _, fl = self.make()
        bd = fl.shuffle_board
        self.assertFalse(bd.open)
        bd.set_board(SYN_FINAL, show=True)
        fl.root.update()
        self.assertTrue(bd.open)
        self.assertEqual(len(bd._cells), 24)
        self.assertIn("已开 0/3", bd.l_count.cget("text"))
        self.assertIn("♥1", bd.l_foot.cget("text"))
        self.assertIn("属性书4", bd.l_foot.cget("text"))

        # 一键高亮「只看重点」
        bd.toggle_focus(True)
        self.assertTrue(bd.focus_high)
        self.assertIn(bd.b_focus, fl._btn_on)
        bd.toggle_focus(False)
        self.assertFalse(bd.focus_high)

        # 点击标记 3 格已开箱 -> 已开满 3/3 ✓；再点一次取消；点重置全部清空
        hrt_i = SYN_FINAL.index("HRT")
        tom_i = SYN_FINAL.index("TOM")
        other_i = next(i for i in range(shuffle.CELLS) if i not in (hrt_i, tom_i))
        bd.toggle_opened(other_i)
        bd.toggle_opened(hrt_i)
        bd.toggle_opened(tom_i)
        self.assertIn("已开满 3/3", bd.l_count.cget("text"))
        self.assertIn("♥0", bd.l_foot.cget("text"))
        self.assertIn("属性书3", bd.l_foot.cget("text"))
        bd.toggle_opened(hrt_i)
        self.assertIn("已开 2/3", bd.l_count.cget("text"))
        bd.reset_opened()
        self.assertEqual(bd.opened, set())
        self.assertIn("已开 0/3", bd.l_count.cget("text"))

        # 缩放与不透明度同步、快捷键隐藏同步
        self.assertTrue(fl.set_scale(1.25))
        self.assertTrue(fl.set_opacity(0.65))
        fl.root.update()
        fl._hidden_user = True
        fl._apply_visibility()
        self.assertFalse(bd.top.winfo_viewable())
        fl._hidden_user = False
        fl._apply_visibility()
        self.assertTrue(bd.top.winfo_viewable())

        if overlay.IS_WIN:
            import ctypes
            want = overlay.WS_EX_NOACTIVATE | overlay.WS_EX_TOOLWINDOW | overlay.WS_EX_TOPMOST
            ex = ctypes.windll.user32.GetWindowLongPtrW(bd.hwnd, overlay.GWL_EXSTYLE)
            self.assertEqual(ex & want, want)
            self.assertFalse(ex & overlay.WS_EX_APPWINDOW)

    def test_hotkey_and_panel_button_lifecycle(self):
        app, fl = self.make(with_watcher=True)
        self.assertIn("shuffle", hotkeys.DEFAULTS)
        self.assertEqual(fl.b_shuffle.cget("text"), "洗牌追踪")

        # 快捷键 Ctrl+Alt+F8：待命 -> 开始追踪 -> 再次按取消追踪
        fl._on_hotkey("shuffle")
        self.assertTrue(app.shuffle_watch.is_tracking())
        self.assertEqual(fl.b_shuffle.cget("text"), "停止追踪")
        fl._on_hotkey("shuffle")
        self.assertFalse(app.shuffle_watch.is_tracking())
        self.assertEqual(fl.b_shuffle.cget("text"), "洗牌追踪")

        # 面板按钮也能启动 / 停止
        fl.toggle_shuffle_track()
        self.assertTrue(app.shuffle_watch.is_tracking())
        fl.toggle_shuffle_track()
        self.assertFalse(app.shuffle_watch.is_tracking())

        # 追踪进行中即使身上有可合成装备，圆标也应优先展示洗牌进度
        fl._on_hotkey("shuffle")
        fl._paint_icon({"state": "game", "badge": 2, "badge_kind": "craft"})
        self.assertEqual(fl.cv.itemcget(fl._t_main, "text"), "洗")
        fl._on_hotkey("shuffle")

        # 模拟追踪完成后，_sync_shuffle 自动弹出 4×6 棋盘，再按快捷键关闭棋盘
        with app.shuffle_watch._lock:
            app.shuffle_watch._state = "DONE"
            app.shuffle_watch._last_board = SYN_FINAL
            app.shuffle_watch._board_seq += 1
            app.shuffle_watch._seq += 1
        fl._sync_shuffle(app.cfg["floater"])
        fl.root.update()
        self.assertTrue(fl.shuffle_board.open)
        self.assertEqual(fl.shuffle_board.board, SYN_FINAL)
        fl._on_hotkey("shuffle")
        self.assertFalse(fl.shuffle_board.open)

        # 关闭 shuffle_auto 时，面板底部状态文字立即从「亮牌自动追踪中」切回「待命」
        app.cfg["floater"]["shuffle_auto"] = False
        with app.shuffle_watch._lock:
            app.shuffle_watch._state = "IDLE"
        fl._sync_shuffle(app.cfg["floater"])
        self.assertFalse(app.shuffle_watch.auto_enabled)
        self.assertIn("待命", fl.l_shuffle.cget("text"))


@unittest.skipUnless(os.environ.get("MIDWAY_SHUFFLE_RGB"), "需设置环境变量 MIDWAY_SHUFFLE_RGB 才跑实机录像回归")
class RealRecordingRegressionTest(unittest.TestCase):
    """开发机实机录制 RGB24 回归测试（早/中/晚 × 30/15 FPS 全线 24/24）。"""

    GT_INIT = (
        "BIG", "BIG", "SML", "BIG", "SML", "BIG",
        "BIG", "BIG", "TOM", "SML", "TOM", "SML",
        "BIG", "BIG", "BIG", "TOM", "SML", "HRT",
        "BIG", "BIG", "BIG", "SML", "SML", "TOM",
    )
    GT_FINAL = (
        "BIG", "TOM", "SML", "SML", "BIG", "TOM",
        "BIG", "SML", "BIG", "HRT", "SML", "SML",
        "BIG", "BIG", "BIG", "BIG", "TOM", "SML",
        "BIG", "BIG", "BIG", "SML", "TOM", "BIG",
    )

    def test_real_recording_all_start_times_and_fps(self):
        path = os.environ["MIDWAY_SHUFFLE_RGB"]
        with open(path, "rb") as f:
            data = f.read()
        fsize = W * H * 3
        for start_s in (10.5, 11.5, 13.0, 15.5, 16.2):
            for step in (1, 2):
                tr = shuffle.ShuffleTracker(W, H)
                for fi in range(int((start_s - 10.0) * 30), int((31.0 - 10.0) * 30), step):
                    if tr.feed(memoryview(data)[fi * fsize:(fi + 1) * fsize], 10.0 + fi / 30.0) == "DONE":
                        break
                self.assertEqual(tr.state, "DONE", (start_s, step))
                self.assertEqual(tuple(tr.init_board), self.GT_INIT, (start_s, step))
                self.assertEqual(tuple(tr.board), self.GT_FINAL, (start_s, step))


if __name__ == "__main__":
    unittest.main()
