---
name: sylixos-skill-audit
description: 复盘近期会话中的 sylixos 技能与 sydb 使用日志，定位缺陷与低效环节，在源仓库优化并做 A/B 实测对比，确认提升后同步技能并经 Magpie 更新。不用于日常板卡操作。
---

# SylixOS 技能复盘与 A/B 优化

## 路径与约束

- `<SKILL_DIR>`：本技能所在目录。
- `sydb` 源仓库：`/home/wangjijie/code/sylixos/sydb`（按环境调整）。
- `sylixos` 源仓库：`/home/wangjijie/code/github/skills`（按环境调整）。
- 禁止直接修改 Magpie 管理的本地技能原件；所有改动只在源仓库完成并经推送与 Magpie 同步生效。

## 工作流

### 1. 采集近期会话

```bash
python3 <SKILL_DIR>/scripts/collect_sessions.py --days 7 --limit 15 --exclude-id <current_conv_id>
```

脚本已自动提取回退、报错、超时、僵尸进程、手删 `/tmp/.sydb`、误用 `kill -9` 与重复 `mkdir` 等信号。对高价值命中会话再定向读取原始 `transcript_full.jsonl`（Antigravity）或 `.jsonl`（Claude Code），重点人工核对脚本难以判定的四类问题：
- 非幂等请求误重试。
- 误用 `stat` 退出码判存在性（不存在仍返回 `0`）。
- 退出后板端残留。
- 新出现的板卡排查需求缺口（如多板隔离、调试取证、日志追踪）。

### 2. 根因归类与现状核对

- 归类为 `sydb` 底层缺陷、`sylixos` 文档或触发边界缺陷、缺失能力三类之一。
- 核对最新源码与提交历史，剔除已修复的历史噪音。
- 产出精简优化清单，写明根因、改动位置及可量化预期收益。

### 3. 冻结基线与 A/B 对比

严格按 [ab-benchmark.md](references/ab-benchmark.md) 的基线冻结、A-B-A-B 轮次、板卡隔离与收尾零残留规范以及放行/否决门槛执行实测（含文档改动时的干净上下文 prompt 对照）。未证明明确提升或触发任一否决项时禁止合入。

### 4. 同步、推送与 Magpie 更新

经用户确认（或当前任务已明确授权）后执行：

1. 在 `sydb` 本地提交改动（无 AI 署名）。
2. 将双架构 `bin/boardd-{arm64,x86_64}`（如有改动含 `bin/board_probe-*.ko`）、`host/sydb.py`、`host/sydb_lib/*.py` 与更新后的 `references/*.md` 同步到 `skills/sylixos/`。
3. 在 `skills` 源仓库运行：
   ```bash
   python3 -X utf8 -B scripts/validate.py
   python3 -X utf8 -B -m unittest discover -s scripts/tests
   ```
4. 本地提交并推送 GitHub，执行同步：
   ```bash
   magpie library skill update sylixos
   ```
   WSL 无 PATH 时调用 `/mnt/c/Users/Administrator/AppData/Local/Programs/magpie/magpie.com library skill update sylixos < /dev/null`。
5. 用 `cmp -s` 核验源仓库与本地安装目录（`~/.gemini/config/skills/sylixos`、`~/.claude/skills/sylixos`）关键文件一致。

### 5. 汇报格式

- 扫描窗口、命中会话数、剔除项与核心发现。
- 优化前后 A/B 实测对照表（按 [ab-benchmark.md](references/ab-benchmark.md) 模板）。
- `sydb` 与 `skills` 的 commit hash、Magpie 同步与 `cmp -s` 结果。
- 未实测范围与残留检查结果。
