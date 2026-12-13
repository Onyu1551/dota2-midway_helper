"""最小化的 Valve VPK v1/v2 只读解析器（仅标准库）。

用途：从 Dota 2 的 pak01_dir.vpk 中读取原版物品脚本与本地化文件，
不需要安装第三方 vpk 库。
"""
from __future__ import annotations

import os
import struct
from dataclasses import dataclass

VPK_SIGNATURE = 0x55AA1234
EMBEDDED_ARCHIVE = 0x7FFF


@dataclass
class VPKEntry:
    path: str
    crc: int
    preload: bytes
    archive_index: int
    offset: int
    length: int


class VPK:
    def __init__(self, dir_path: str):
        if not dir_path.endswith("_dir.vpk"):
            raise ValueError("需要传入 *_dir.vpk 文件路径")
        self.dir_path = dir_path
        self._prefix = dir_path[: -len("dir.vpk")]  # 例如 .../pak01_
        self.entries: dict[str, VPKEntry] = {}
        self._data_base = 0
        self._parse()

    @staticmethod
    def _read_cstr(buf: bytes, pos: int) -> tuple[str, int]:
        end = buf.index(b"\x00", pos)
        return buf[pos:end].decode("utf-8", errors="replace"), end + 1

    def _parse(self) -> None:
        with open(self.dir_path, "rb") as f:
            head = f.read(12)
            sig, version, tree_size = struct.unpack("<III", head)
            if sig != VPK_SIGNATURE:
                raise ValueError(f"不是 VPK 文件: {self.dir_path}")
            if version == 1:
                header_size = 12
            elif version == 2:
                header_size = 28
                f.read(16)
            else:
                raise ValueError(f"不支持的 VPK 版本 {version}")
            tree = f.read(tree_size)
        self._data_base = header_size + tree_size

        pos = 0
        while True:
            ext, pos = self._read_cstr(tree, pos)
            if not ext:
                break
            while True:
                directory, pos = self._read_cstr(tree, pos)
                if not directory:
                    break
                while True:
                    name, pos = self._read_cstr(tree, pos)
                    if not name:
                        break
                    crc, preload_len, arch, off, length, term = struct.unpack_from(
                        "<IHHIIH", tree, pos
                    )
                    pos += 18
                    if term != 0xFFFF:
                        raise ValueError("VPK 目录树损坏")
                    preload = tree[pos : pos + preload_len]
                    pos += preload_len
                    d = "" if directory.strip() == "" else directory + "/"
                    e = "" if ext.strip() == "" else "." + ext
                    full = f"{d}{name}{e}".lower()
                    self.entries[full] = VPKEntry(full, crc, preload, arch, off, length)

    def find(self, substring: str) -> list[str]:
        s = substring.lower()
        return sorted(p for p in self.entries if s in p)

    def __contains__(self, path: str) -> bool:
        return path.lower() in self.entries

    def read(self, path: str) -> bytes:
        e = self.entries[path.lower()]
        data = e.preload
        if e.length:
            if e.archive_index == EMBEDDED_ARCHIVE:
                fp, off = self.dir_path, self._data_base + e.offset
            else:
                fp, off = f"{self._prefix}{e.archive_index:03d}.vpk", e.offset
            with open(fp, "rb") as f:
                f.seek(off)
                data += f.read(e.length)
        return data

    def read_text(self, path: str) -> str:
        raw = self.read(path)
        if raw.startswith(b"\xef\xbb\xbf"):
            raw = raw[3:]
        elif raw.startswith((b"\xff\xfe", b"\xfe\xff")):
            return raw.decode("utf-16")
        return raw.decode("utf-8", errors="replace")


def open_if_exists(path: str) -> VPK | None:
    return VPK(path) if os.path.isfile(path) else None
