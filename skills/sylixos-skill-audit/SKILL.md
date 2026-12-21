---
name: sylixos-skill-audit
description: 复盘近期 Antigravity 与 Claude Code 会话中的 SylixOS 板卡操作日志，定位 sylixos 技能文档与 sydb 工具的缺陷、回退原因与低效环节，在 agent_sydb 与 skills 源仓库实施优化并对优化前后做定量 A/B 对比测试；确认有明确提升且无回归后，同步至 sylixos 技能、推送 GitHub 并经 Magpie 更新。适用于定期巡检或复盘 sylixos/sydb 使用体验、执行优化前后 A/B 验证并发布；不用于日常板卡操作（走 sylixos 技能）或单次业务代码 bug 排查。
---

# SylixOS 技能复盘与 A/B 优化

## 路径约定

- `<SKILL_DIR>`：本技能所在目录。
- `sydb` 底层源码仓库：`/home/wangjijie/workspace/agent_sydb`（按当前环境调整）。
- `sylixos` 技能源仓库：`/home/wangjijie/code/github/skills`（按当前环境调整）。
- 禁止直接修改 Magpie 管理的本地技能原件，所有改动只在源仓库完成并经推送与 Magpie 同步生效。

## 工作流

### 1. 采集近期会话并提取问题信号

运行采集脚本扫描近期 Antigravity 与 Claude Code 日志：

```bash
python3 <SKILL_DIR>/scripts/collect_sessions.py --days 7 --limit 15 --exclude-id <current_conv_id>
```

重点关注四类信号：
- `sylixos` 技能未加载，或板卡操作回退到 `telnet_runner.py`、`ftp_client.py`、裸 `telnet`。
- `sydb` 报错与异常：`SydbError`、`Traceback`、超时断连、非幂等误重试、`Z` 僵尸进程、退出后板端残留。
- 高频低效操作：逐级多次 `mkdir`、误用 `stat` 退出码判存在性、手删 `/tmp/.sydb`、误用 Linux `kill -9`、重复串行调用。
- 新出现的板卡排查需求缺口（如多板隔离、调试取证、日志追踪）。

对高价值命中会话，再定向读取原始 `transcript_full.jsonl`（Antigravity）或 `.jsonl`（Claude Code）复核命令上下文与真实输出。

### 2. 根因归类与现状核对

- 将每个问题归类为三类之一：`agent_sydb` 底层缺陷、`sylixos` 文档或触发边界缺陷、缺失能力。
- 逐项核对当前最新源码与提交历史，剔除已在近期 commit 中修复的历史噪音。
- 产出精简优化清单，每项写明根因、改动位置及可量化的预期收益。

### 3. 冻结基线与 A/B 对比测试

按 [ab-benchmark.md](references/ab-benchmark.md) 冻结优化前基线 A，在同一板卡、同一场景集上交替对比 A（优化前）与 B（优化后）：

- 执行构建与全量回归：`make all`、`make test-unit`、`make test-e2e BOARD=<ip> PORT=23987`、`make test-scenarios BOARD=<ip> PORT=23987`。
- 涉及 `SKILL.md` 或 `references/*.md` 改动时，补充干净上下文的 prompt 触发与命令选择 A/B 对照。
- 未证明相对基线有明确提升，或出现性能退化、新报错、板端残留时，不得合入。

### 4. 同步、推送与 Magpie 更新

经用户确认（或当前任务已明确授权）后执行：

1. 在 `agent_sydb` 本地提交改动（无 AI 署名）。
2. 将双架构 `bin/boardd-{arm64,x86_64}`（如有改动含 `bin/board_probe-*.ko`）、`host/sydb.py`、`host/sydb_lib/*.py` 与更新后的 `references/*.md` 同步到 `skills/sylixos/`。
3. 在 `skills` 源仓库运行：
   ```bash
   python3 -X utf8 -B scripts/validate.py
   python3 -X utf8 -B -m unittest discover -s scripts/tests
   ```
4. 本地提交并推送 GitHub，然后同步到本地：
   ```bash
   magpie library skill update sylixos
   ```
   （WSL 无 PATH 时调用 `/mnt/c/Users/Administrator/AppData/Local/Programs/magpie/magpie.com library skill update sylixos < /dev/null`。）
5. 用 `cmp -s` 核验源仓库与本地安装目录（`~/.gemini/config/skills/sylixos`、`~/.claude/skills/sylixos`）关键文件完全一致。

### 5. 汇报格式

- 扫描窗口、命中会话数、剔除项与核心发现。
- 优化前后 A/B 实测对照表（明确单位、轮次与中位数）。
- `agent_sydb` 与 `skills` 的 commit hash、Magpie 同步与 `cmp -s` 结果。
- 未实测范围（如无实板时仅完成交叉编译的架构）与残留检查结果。

## 纪律

- 实板测试前确认目标板未被其他会话占用，不改动或删除板卡原有业务进程与容器。
- 测试结束直接执行 `sydb shutdown`，并用独立 Telnet 复核 `ps`、`/tmp/.sydb`、`/tmp/sydb`、`/dev/board_probe` 零残留。
