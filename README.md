# 选取率参考数据（自动生成）

这个分支只放迷乱奇境助手的选取率参考数据 `meta_stats.json`，由 main 分支的
`.github/workflows/update-meta-stats.yml` 每天北京时间凌晨 04:00 自动更新，请不要手动修改。

- 最近一次数据：2026-12-24
- 生成脚本：`tools/update_meta_stats.py`（Steam 全服样本 + Midway of Madness 公开的难度 5+ 胜利构筑）
- 每位英雄还附带最多 5 套高难通关路线（`heroes[npc].builds`，难度 6+ 优先，不够补难度 5）
- 助手启动后会在后台从 jsDelivr / GitHub 拉取这个文件，有更新就自动热替换，不用重启。
