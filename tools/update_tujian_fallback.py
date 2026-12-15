"""更新随程序发布的内置兜底图鉴 midway/tujian_fallback.json（数据出处：迷乱奇境图鉴 https://miluantujian.com/）。

用法：python tools/update_tujian_fallback.py               从 miluantujian.com 下载最新图鉴
      python tools/update_tujian_fallback.py data/tujian.json  用本机已下载的图鉴（trim 后的 JSON）
只在发版前手动运行；写出的是紧凑 JSON，保留 source / version / built / game_version 等出处字段。
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from midway import tujian  # noqa: E402

OUT = os.path.join(ROOT, "midway", "tujian_fallback.json")


def main(argv: list[str]) -> int:
    if argv:
        with open(argv[0], encoding="utf-8") as f:
            data = tujian.validate(json.load(f))
    else:
        data, _ = tujian.fetch()
    old, _ = tujian._read_json(OUT)
    if old and tujian._key(old)[0] > tujian._key(data)[0]:
        print(f"现有内置图鉴（{old.get('built')}）比这份（{data.get('built')}）新，不覆盖。")
        return 1
    text = tujian.dumps_compact(data)
    tujian._write_atomic(OUT, text)
    print(f"已写入 {os.path.relpath(OUT, ROOT)}：{len(data['heroes'])} 名英雄，图鉴日期 {data.get('built')}，"
          f"{len(text.encode('utf-8')) // 1024} KB（来源 {data.get('source') or tujian.SITE}）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
