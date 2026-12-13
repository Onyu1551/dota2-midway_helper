"""Valve KeyValues (KV1 文本格式) 解析器，仅标准库。

支持：引号/非引号 token、// 注释、[$WIN32] 之类的条件标记（忽略）、#base/#include（忽略）、
重复键（后者覆盖前者）。足够解析 items.txt、npc_items_custom.txt 和本地化文件。
"""
from __future__ import annotations

import re

_TOKEN = re.compile(
    r'"((?:[^"\\]|\\.)*)"'      # 1: 引号字符串
    r"|(\{)|(\})"               # 2/3: 花括号
    r"|//[^\n]*"                # 注释
    r"|\[[^\]\n]*\]"            # 条件标记
    r"|([^\s{}\"\[\]]+)"        # 4: 非引号 token
    r"|\s+",
    re.S,
)
_ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", '"': '"'}


def _unescape(s: str) -> str:
    if "\\" not in s:
        return s
    return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m.group(1), "\\" + m.group(1)), s)


def _tokens(text: str):
    for m in _TOKEN.finditer(text):
        q, lb, rb, bare = m.group(1), m.group(2), m.group(3), m.group(4)
        if q is not None:
            yield "str", _unescape(q)
        elif lb:
            yield "{", None
        elif rb:
            yield "}", None
        elif bare is not None:
            yield "str", bare


def loads(text: str) -> dict:
    """把 KV 文本解析为嵌套 dict。顶层通常只有一个根键，例如 {"DOTAAbilities": {...}}。"""
    if text.startswith("\ufeff"):
        text = text[1:]
    root: dict = {}
    stack = [root]
    key: str | None = None
    for kind, val in _tokens(text):
        cur = stack[-1]
        if kind == "str":
            if key is None:
                if val.startswith("#") and len(stack) == 1:
                    key = "\0directive"  # #base "xxx"：下一个 token 作为它的值被丢弃
                    continue
                key = val
            else:
                if key != "\0directive":
                    cur[key] = val
                key = None
        elif kind == "{":
            new: dict = {}
            if key is None or key == "\0directive":
                key = f"\0anon{len(cur)}"
            existing = cur.get(key)
            if isinstance(existing, dict):
                new = existing  # 同名块合并
            cur[key] = new
            stack.append(new)
            key = None
        else:  # "}"
            if len(stack) > 1:
                stack.pop()
            key = None
    return root


def load_file(path: str) -> dict:
    with open(path, "rb") as f:
        raw = f.read()
    return loads(decode_bytes(raw))


def decode_bytes(raw: bytes) -> str:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return raw.decode("utf-8", errors="replace")


def lower_keys(d: dict) -> dict:
    """浅层把键转小写（Valve 的键大小写不敏感）。"""
    return {k.lower(): v for k, v in d.items()}


def tokens_section(loc: dict) -> dict:
    """从本地化文件结构 {"lang": {"Tokens": {...}}} 中取出 Tokens（键已小写）。"""
    for top in loc.values():
        if isinstance(top, dict):
            for k, v in top.items():
                if k.lower() == "tokens" and isinstance(v, dict):
                    return {kk.lower(): vv for kk, vv in v.items() if isinstance(vv, str)}
    return {}
