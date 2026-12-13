"""Source 2 编译资源（*_c）里的二进制 KV3（v5，LZ4 压缩或不压缩）读取。仅标准库。

- strings()：只取字符串表。成就定义只需要这个。
- parse()：解析完整的对象结构，转成 dict / list / str / int / float / bool / None。
  英雄物品池（dark_carnival_game_mode_item_pool.vdata_c）和商店规则
  （dark_carnival_game_mode.vdata_c）用它读取。

v5 数据块布局（按本机文件核对过）：
  头部 120 字节，之后是两个分别压缩的缓冲区。
  缓冲区 1：字符串区（以 \\0 分隔）、4 字节对齐后的整数区（第一个是字符串个数）、8 字节区。
  缓冲区 2：每个对象的成员数（u32 × 对象数）、字节区、2/4/8 字节区（各自对齐）、类型区、结尾标记。
解析完会检查每个区是否正好用完，格式有变化时报错而不是给出错误数据。
"""
from __future__ import annotations

import struct

KV3_V5 = 0x4B563305
_TRAILER = 0xFFEEDD00

# 节点类型（与 Source 2 的 KV3 二进制格式一致）
T_NULL, T_BOOL, T_INT64, T_UINT64, T_DOUBLE, T_STRING, T_BLOB, T_ARRAY, T_OBJECT, T_ARRAY_TYPED = range(1, 11)
T_INT32, T_UINT32, T_TRUE, T_FALSE, T_INT64_ZERO, T_INT64_ONE, T_DOUBLE_ZERO, T_DOUBLE_ONE = range(11, 19)
T_FLOAT, T_INT16, T_UINT16 = 19, 20, 21
T_INT32_AS_BYTE, T_ARRAY_BYTE_LENGTH, T_ARRAY_AUX = 23, 24, 25  # 25：元素值放在缓冲区 1 的辅助区
_CONST = {T_NULL: None, T_TRUE: True, T_FALSE: False, T_INT64_ZERO: 0, T_INT64_ONE: 1,
          T_DOUBLE_ZERO: 0.0, T_DOUBLE_ONE: 1.0}


class KV3Error(ValueError):
    pass


def block_table(raw: bytes) -> dict[str, tuple[int, int]]:
    """解析资源文件头部的块表，返回 {块类型: (起始偏移, 大小)}，例如 DATA、RED2。"""
    if len(raw) < 16:
        raise KV3Error("资源文件太短")
    _size, _header_version, _version, block_offset, block_count = struct.unpack_from("<IHHII", raw, 0)
    pos = 8 + block_offset
    table = {}
    for _ in range(block_count):
        if pos + 12 > len(raw):
            raise KV3Error("资源块表越界")
        kind = raw[pos:pos + 4].decode("ascii", "replace")
        off, size = struct.unpack_from("<II", raw, pos + 4)
        table[kind] = (pos + 4 + off, size)
        pos += 12
    return table


def resource_blocks(raw: bytes) -> dict[str, bytes]:
    """返回 {块类型: 块数据}。"""
    return {k: raw[s:s + n] for k, (s, n) in block_table(raw).items()}


def lz4_block_decompress(src: bytes, size: int) -> bytes:
    """标准 LZ4 块格式解压（不含帧头）。"""
    dst = bytearray()
    i, n = 0, len(src)
    try:
        while i < n:
            token = src[i]
            i += 1
            lit = token >> 4
            if lit == 15:
                while True:
                    b = src[i]
                    i += 1
                    lit += b
                    if b != 255:
                        break
            dst += src[i:i + lit]
            i += lit
            if i >= n:
                break
            offset = src[i] | (src[i + 1] << 8)
            i += 2
            if offset == 0 or offset > len(dst):
                raise KV3Error("LZ4 数据损坏")
            match = token & 15
            if match == 15:
                while True:
                    b = src[i]
                    i += 1
                    match += b
                    if b != 255:
                        break
            match += 4
            start = len(dst) - offset
            if offset >= match:
                dst += dst[start:start + match]
            else:  # 重叠拷贝
                for k in range(match):
                    dst.append(dst[start + k])
    except IndexError as e:
        raise KV3Error("LZ4 数据被截断") from e
    if len(dst) != size:
        raise KV3Error(f"LZ4 解压长度不符：{len(dst)} != {size}")
    return bytes(dst)


def strings(data: bytes) -> list[str]:
    """从 KV3 v5 数据块取出字符串表（按出现顺序）。"""
    if len(data) < 120:
        raise KV3Error("KV3 数据太短")
    magic = struct.unpack_from("<I", data, 0)[0]
    if magic != KV3_V5:
        raise KV3Error(f"不支持的 KV3 版本：{magic:#x}")
    method = struct.unpack_from("<I", data, 20)[0]
    bytes_count = struct.unpack_from("<I", data, 28)[0]
    block_count, block_total = struct.unpack_from("<II", data, 56)
    size1, packed1, size2, packed2 = struct.unpack_from("<IIII", data, 72)
    if block_count or block_total:
        raise KV3Error("暂不支持带二进制块的 KV3")
    start = len(data) - (packed1 + packed2)
    if start < 0:
        raise KV3Error("KV3 压缩长度不符")
    chunk = data[start:start + packed1]
    if method == 0:
        buf = chunk
    elif method == 1:
        buf = lz4_block_decompress(chunk, size1)
    else:
        raise KV3Error(f"不支持的 KV3 压缩方式：{method}")
    if bytes_count > len(buf):
        raise KV3Error("KV3 字符串区越界")
    out = [s.decode("utf-8", "replace") for s in buf[:bytes_count].split(b"\0") if s]
    # 紧跟在字符串区后（4 字节对齐）的第一个整数是字符串个数，用来确认格式没变
    count_at = (bytes_count + 3) & ~3
    if count_at + 4 > len(buf) or struct.unpack_from("<I", buf, count_at)[0] != len(out):
        raise KV3Error("KV3 字符串表格式与预期不符")
    return out


def resource_strings(raw: bytes) -> list[str]:
    data = resource_blocks(raw).get("DATA")
    if data is None:
        raise KV3Error("资源文件里没有 DATA 块")
    return strings(data)


# ---------------------------------------------------------------- 完整解析

def _align(pos: int, n: int) -> int:
    return (pos + n - 1) & ~(n - 1)


def _buffers(data: bytes) -> tuple[dict, bytes, bytes]:
    """校验 v5 头部并解压两个缓冲区，返回 (头部字段, 缓冲区1, 缓冲区2)。"""
    if len(data) < 120:
        raise KV3Error("KV3 数据太短")
    if struct.unpack_from("<I", data, 0)[0] != KV3_V5:
        raise KV3Error(f"不支持的 KV3 版本：{struct.unpack_from('<I', data, 0)[0]:#x}")
    u = lambda off: struct.unpack_from("<I", data, off)[0]  # noqa: E731
    h = {
        "method": u(20), "bytes1": u(28), "ints1": u(32), "eights1": u(36), "types": u(40),
        "size": u(48), "packed": u(52), "blocks": u(56), "block_bytes": u(60), "v4a": u(64), "v4b": u(68),
        "size1": u(72), "packed1": u(76), "size2": u(80), "packed2": u(84),
        "bytes2": u(88), "shorts2": u(92), "ints2": u(96), "eights2": u(100), "objects": u(108),
    }
    if h["blocks"] or h["block_bytes"]:
        raise KV3Error("暂不支持带二进制块的 KV3")
    if h["v4a"] or h["v4b"]:
        raise KV3Error("KV3 头部有未知字段，格式可能变了")
    if h["size1"] + h["size2"] != h["size"]:
        raise KV3Error("KV3 缓冲区长度不符")
    if h["method"] == 0:  # 不压缩：两个缓冲区原样跟在头部后面
        if 120 + h["size"] != len(data):
            raise KV3Error("KV3 未压缩数据长度不符")
        return h, data[120:120 + h["size1"]], data[120 + h["size1"]:]
    if h["method"] != 1:
        raise KV3Error(f"不支持的 KV3 压缩方式：{h['method']}")
    start = len(data) - (h["packed1"] + h["packed2"])
    if start < 120:
        raise KV3Error("KV3 压缩长度不符")
    b1 = lz4_block_decompress(data[start:start + h["packed1"]], h["size1"])
    b2 = lz4_block_decompress(data[start + h["packed1"]:], h["size2"])
    return h, b1, b2


class _Streams:
    """一组按顺序读取的定长值区：字节、2 字节、4 字节、8 字节。"""

    def __init__(self, b: bytes, s: bytes, i: bytes, e: bytes):
        self.b, self.s, self.i, self.e = b, s, i, e
        self.bi = self.si = self.ii = self.ei = 0

    def used(self) -> tuple[int, int, int, int]:
        return self.bi, 2 * self.si, 4 * self.ii, 8 * self.ei

    def sizes(self) -> tuple[int, int, int, int]:
        return len(self.b), len(self.s), len(self.i), len(self.e)

    def byte(self) -> int:
        v = self.b[self.bi]
        self.bi += 1
        return v

    def short(self, fmt: str):
        v = struct.unpack_from(fmt, self.s, 2 * self.si)[0]
        self.si += 1
        return v

    def int(self, fmt: str = "<i"):
        v = struct.unpack_from(fmt, self.i, 4 * self.ii)[0]
        self.ii += 1
        return v

    def eight(self, fmt: str):
        v = struct.unpack_from(fmt, self.e, 8 * self.ei)[0]
        self.ei += 1
        return v


def _string_table(buf: bytes, h: dict) -> tuple[list[str], _Streams]:
    """缓冲区 1：字符串区、整数区（第一个整数是字符串个数，其余是辅助数组的值）、8 字节区（辅助数组的值）。"""
    ints_at = _align(h["bytes1"], 4)
    eights_at = _align(ints_at + 4 * h["ints1"], 8) if h["eights1"] else ints_at + 4 * h["ints1"]
    if h["ints1"] < 1 or eights_at + 8 * h["eights1"] != len(buf):
        raise KV3Error("KV3 字符串缓冲区布局与预期不符")
    count = struct.unpack_from("<I", buf, ints_at)[0]
    out, pos = [], 0
    for _ in range(count):
        z = buf.find(b"\0", pos, h["bytes1"])
        if z < 0:
            raise KV3Error("KV3 字符串表被截断")
        out.append(buf[pos:z].decode("utf-8", "replace"))
        pos = z + 1
    if pos != h["bytes1"]:
        raise KV3Error("KV3 字符串个数与字符串区长度不符")
    aux = _Streams(b"", b"", buf[ints_at + 4:ints_at + 4 * h["ints1"]], buf[eights_at:eights_at + 8 * h["eights1"]])
    return out, aux


class _Reader:
    """按顺序从缓冲区 2 取值；类型 25 的数组元素从缓冲区 1 的辅助区取。"""

    def __init__(self, buf: bytes, h: dict, table: list[str], aux: _Streams):
        self.table, self.aux = table, aux
        n_obj = h["objects"]
        pos = 4 * n_obj
        self.counts = struct.unpack_from(f"<{n_obj}I", buf, 0)
        regions = []
        for size, align in ((h["bytes2"], 1), (2 * h["shorts2"], 2), (4 * h["ints2"], 4), (8 * h["eights2"], 8)):
            if size:
                pos = _align(pos, align)
            regions.append(buf[pos:pos + size])
            pos += size
        self.main = _Streams(*regions)
        self.types = buf[pos:pos + h["types"]]
        pos += h["types"]
        if pos + 4 != len(buf) or struct.unpack_from("<I", buf, pos)[0] != _TRAILER:
            raise KV3Error("KV3 数据缓冲区布局与预期不符")
        self.ci = self.ti = 0

    def finish(self):
        used = (self.ci, self.ti, self.main.used(), self.aux.used())
        sizes = (len(self.counts), len(self.types), self.main.sizes(), self.aux.sizes())
        if used != sizes:
            raise KV3Error(f"KV3 数据没有正好读完：{used} != {sizes}")

    def type(self) -> int:
        t = self.types[self.ti]
        self.ti += 1
        if t & 0x80:  # 后面跟一个标志字节（资源引用、音效名之类），这里不需要
            t &= 0x3F
            self.ti += 1
        return t

    def scalar(self, t: int, s: _Streams):
        if t in _CONST:
            return _CONST[t]
        if t == T_STRING:
            i = s.int()
            if i == -1:
                return ""
            if not 0 <= i < len(self.table):
                raise KV3Error("KV3 字符串编号越界")
            return self.table[i]
        if t == T_INT32:
            return s.int("<i")
        if t == T_UINT32:
            return s.int("<I")
        if t == T_FLOAT:
            return s.int("<f")
        if t == T_DOUBLE:
            return s.eight("<d")
        if t == T_INT64:
            return s.eight("<q")
        if t == T_UINT64:
            return s.eight("<Q")
        if t == T_INT16:
            return s.short("<h")
        if t == T_UINT16:
            return s.short("<H")
        if t == T_BOOL:
            return s.byte() != 0
        if t == T_INT32_AS_BYTE:
            return s.byte()
        raise KV3Error(f"不支持的 KV3 节点类型：{t}")

    def value(self, t: int):
        m = self.main
        if t == T_OBJECT:
            n = self.counts[self.ci]
            self.ci += 1
            obj = {}
            for _ in range(n):
                key = self.scalar(T_STRING, m)
                obj[key] = self.value(self.type())
            return obj
        if t == T_ARRAY:
            n = m.int()
            return [self.value(self.type()) for _ in range(n)]
        if t in (T_ARRAY_TYPED, T_ARRAY_BYTE_LENGTH):
            n = m.int() if t == T_ARRAY_TYPED else m.byte()
            sub = self.type()
            return [self.value(sub) for _ in range(n)]
        if t == T_ARRAY_AUX:
            n = m.byte()
            sub = self.type()
            if sub in (T_OBJECT, T_ARRAY, T_ARRAY_TYPED, T_ARRAY_BYTE_LENGTH, T_ARRAY_AUX):
                raise KV3Error("辅助区数组里出现了嵌套结构，暂不支持")
            return [self.scalar(sub, self.aux) for _ in range(n)]
        return self.scalar(t, m)


def parse(data: bytes):
    """把 KV3 v5 数据块解析成 Python 对象。格式和预期不一致时抛出 KV3Error。"""
    h, b1, b2 = _buffers(data)
    table, aux = _string_table(b1, h)
    r = _Reader(b2, h, table, aux)
    try:
        root = r.value(r.type())
    except (IndexError, struct.error) as e:
        raise KV3Error("KV3 数据被截断") from e
    r.finish()
    return root


def resource_parse(raw: bytes):
    data = resource_blocks(raw).get("DATA")
    if data is None:
        raise KV3Error("资源文件里没有 DATA 块")
    return parse(data)
