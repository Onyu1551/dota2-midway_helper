"""Source 2 贴图（*.vtex_c）解码成 RGBA，并编码为 PNG。仅标准库。

物品图标是 88×64 的 DXT5 贴图；这里支持 DXT1、DXT5、RGBA8888、BGRA8888 和内嵌 PNG，
够用来读 panorama/images/items/ 下的图标。
"""
from __future__ import annotations

import struct
import zlib

from . import kv3

FMT_DXT1, FMT_DXT5, FMT_RGBA8888, FMT_PNG_RGBA8888, FMT_PNG_DXT5, FMT_BGRA8888 = 1, 2, 4, 16, 18, 28
EXTRA_FILL_TO_POWER_OF_TWO, EXTRA_COMPRESSED_MIP_SIZE = 3, 4


class VTexError(ValueError):
    pass


def _mip_size(fmt: int, w: int, h: int) -> int:
    if fmt in (FMT_DXT1, FMT_DXT5):
        block = 8 if fmt == FMT_DXT1 else 16
        return max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * block
    if fmt in (FMT_RGBA8888, FMT_BGRA8888):
        return w * h * 4
    raise VTexError(f"不支持的贴图格式 {fmt}")


def _rgb565(c: int) -> tuple[int, int, int]:
    r, g, b = (c >> 11) & 31, (c >> 5) & 63, c & 31
    return (r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)


def _decode_bc(data: bytes, w: int, h: int, dxt5: bool) -> bytes:
    out = bytearray(w * h * 4)
    bw, bh = (w + 3) // 4, (h + 3) // 4
    block = 16 if dxt5 else 8
    if len(data) < bw * bh * block:
        raise VTexError("贴图数据不完整")
    pos = 0
    for by in range(bh):
        for bx in range(bw):
            if dxt5:
                a0, a1 = data[pos], data[pos + 1]
                abits = int.from_bytes(data[pos + 2:pos + 8], "little")
                if a0 > a1:
                    alphas = [a0, a1] + [((7 - i) * a0 + i * a1) // 7 for i in range(1, 7)]
                else:
                    alphas = [a0, a1] + [((5 - i) * a0 + i * a1) // 5 for i in range(1, 5)] + [0, 255]
                cpos = pos + 8
            else:
                abits, alphas, cpos = 0, None, pos
            c0, c1, cbits = struct.unpack_from("<HHI", data, cpos)
            p0, p1 = _rgb565(c0), _rgb565(c1)
            if dxt5 or c0 > c1:
                p2 = tuple((2 * a + b) // 3 for a, b in zip(p0, p1))
                p3 = tuple((a + 2 * b) // 3 for a, b in zip(p0, p1))
                cols = [p0 + (255,), p1 + (255,), p2 + (255,), p3 + (255,)]
            else:
                p2 = tuple((a + b) // 2 for a, b in zip(p0, p1))
                cols = [p0 + (255,), p1 + (255,), p2 + (255,), (0, 0, 0, 0)]
            pos += block
            for py in range(4):
                y = by * 4 + py
                if y >= h:
                    break
                row = y * w
                for px in range(4):
                    x = bx * 4 + px
                    if x >= w:
                        continue
                    i = py * 4 + px
                    c = cols[(cbits >> (2 * i)) & 3]
                    o = (row + x) * 4
                    out[o] = c[0]
                    out[o + 1] = c[1]
                    out[o + 2] = c[2]
                    out[o + 3] = alphas[(abits >> (3 * i)) & 7] if dxt5 else c[3]
    return bytes(out)


def _is_ycocg(raw: bytes, table: dict) -> bool:
    """编辑信息块里有「Image YCoCg Conversion」时，DXT5 里存的是 Co/Cg/缩放/亮度，而不是 RGBA。"""
    if "RED2" in table:
        start, size = table["RED2"]
        try:
            return any("YCoCg" in s for s in kv3.strings(raw[start:start + size]))
        except kv3.KV3Error:
            pass
    return b"YCoCg Conversion" in raw


def _ycocg_to_rgba(px: bytes) -> bytes:
    # 解码公式见 van Waveren & Castaño《Real-Time YCoCg-DXT Compression》：R=Co，G=Cg，B=缩放，A=亮度
    out = bytearray(len(px))
    for i in range(0, len(px), 4):
        scale = px[i + 2] / 8 + 1
        co = (px[i] - 128) / scale
        cg = (px[i + 1] - 128) / scale
        y = px[i + 3]
        for j, v in enumerate((y + co - cg, y + cg, y - co - cg)):
            out[i + j] = 0 if v < 0 else 255 if v > 255 else int(v + 0.5)
        out[i + 3] = 255
    return bytes(out)


def decode(raw: bytes) -> tuple[int, int, bytes]:
    """返回 (宽, 高, RGBA 像素)。内嵌 PNG 的贴图返回 (0, 0, PNG 原始字节)。"""
    table = kv3.block_table(raw)
    if "DATA" not in table:
        raise VTexError("贴图文件里没有 DATA 块")
    start, size = table["DATA"]
    d = raw[start:start + size]
    if len(d) < 40:
        raise VTexError("贴图头太短")
    width, height, _depth, fmt, mips = struct.unpack_from("<HHHBB", d, 20)
    extra_off, extra_count = struct.unpack_from("<II", d, 32)
    crop = None
    compressed: list[int] | None = None
    pos = 32 + extra_off
    for _ in range(extra_count):
        kind, off, length = struct.unpack_from("<III", d, pos)
        body = d[pos + 4 + off:pos + 4 + off + length]
        if kind == EXTRA_FILL_TO_POWER_OF_TWO and len(body) >= 6:
            _, nw, nh = struct.unpack_from("<HHH", body, 0)
            if 0 < nw <= width and 0 < nh <= height:
                crop = (nw, nh)
        elif kind == EXTRA_COMPRESSED_MIP_SIZE and len(body) >= 12:
            count = struct.unpack_from("<I", body, 8)[0]
            compressed = list(struct.unpack_from(f"<{count}i", body, 12))
        pos += 12
    pixels = raw[start + size:]  # 贴图数据紧跟在 DATA 块后面，从最小的 mip 存到最大的

    if fmt in (FMT_PNG_RGBA8888, FMT_PNG_DXT5):
        i = pixels.find(b"\x89PNG")
        if i < 0:
            raise VTexError("没找到内嵌 PNG")
        return 0, 0, pixels[i:]

    mips = max(1, mips)
    full = _mip_size(fmt, width, height)
    if compressed and len(compressed) >= mips:
        # 压缩存储时 compressed[i] 是第 i 级 mip 的压缩大小，同样按从小到大的顺序排列
        skip = sum(compressed[i] for i in range(1, mips))
        chunk = pixels[skip:skip + compressed[0]]
        data = chunk if compressed[0] == full else kv3.lz4_block_decompress(chunk, full)
    else:
        skip = sum(_mip_size(fmt, max(1, width >> i), max(1, height >> i)) for i in range(1, mips))
        data = pixels[skip:skip + full]
    if len(data) < full:
        raise VTexError("贴图数据被截断")

    if fmt in (FMT_DXT1, FMT_DXT5):
        rgba = _decode_bc(data, width, height, fmt == FMT_DXT5)
        if fmt == FMT_DXT5 and _is_ycocg(raw, table):
            rgba = _ycocg_to_rgba(rgba)
    elif fmt == FMT_RGBA8888:
        rgba = bytes(data[:full])
    else:  # BGRA8888
        b = bytearray(data[:full])
        b[0::4], b[2::4] = b[2::4], b[0::4]
        rgba = bytes(b)
    if crop and crop != (width, height):
        nw, nh = crop
        rgba = b"".join(rgba[y * width * 4:y * width * 4 + nw * 4] for y in range(nh))
        width, height = nw, nh
    return width, height, rgba


def resize(w: int, h: int, rgba: bytes, new_h: int) -> tuple[int, int, bytes]:
    """按面积平均缩放到指定高度（宽度等比）。"""
    if new_h <= 0 or new_h == h:
        return w, h, rgba
    new_w = max(1, round(w * new_h / h))
    sx, sy = w / new_w, h / new_h
    out = bytearray(new_w * new_h * 4)
    for ny in range(new_h):
        y0, y1 = int(ny * sy), max(int(ny * sy) + 1, int((ny + 1) * sy))
        for nx in range(new_w):
            x0, x1 = int(nx * sx), max(int(nx * sx) + 1, int((nx + 1) * sx))
            acc = [0, 0, 0, 0]
            n = 0
            for y in range(y0, min(y1, h)):
                base = y * w * 4
                for x in range(x0, min(x1, w)):
                    o = base + x * 4
                    a = rgba[o + 3]
                    acc[0] += rgba[o] * a
                    acc[1] += rgba[o + 1] * a
                    acc[2] += rgba[o + 2] * a
                    acc[3] += a
                    n += 1
            o = (ny * new_w + nx) * 4
            if acc[3]:
                out[o], out[o + 1], out[o + 2] = (acc[0] // acc[3], acc[1] // acc[3], acc[2] // acc[3])
            out[o + 3] = acc[3] // max(1, n)
    return new_w, new_h, bytes(out)


def to_png(w: int, h: int, rgba: bytes) -> bytes:
    rows = b"".join(b"\x00" + rgba[y * w * 4:(y + 1) * w * 4] for y in range(h))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))
