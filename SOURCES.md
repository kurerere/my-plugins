# 来源与资料边界

个人技能整理自全局安装，以及 `_mksh`、`ecsd++`、`ecsd2`、`sbase`、`cmd_relic`、Node 等工作区中的自定义内容。

- `sylixos` 合并原 `ecs-docs`、`jsre-api`、`sylixos-usage`、`vsoa-docs`、`realevo-stream`、`sylixos-ext-skill`、`sylixos-gdb`、`sylixos-porting`、`armory-usage`，并合入自研 `sydb`（含零依赖 `sydb.py` 与预编译双架构 `arm64`/`x86_64` 的 `boardd` 与 `board_probe.ko`）作为对应架构板卡主用工具。原 FTP/Telnet 脚本保留作为通用与备用路径。其中 RealEvo-Stream CLI（`rl-*`）、C/C++ 移植工作流与 Armory 打包发布边界整理自实际 SylixOS 移植实践与本机工具核对，已剥离项目特定路径与命名。
- 底层 SylixOS、ECS、JSRE、VSOA、Armory 手册，以及 RealEvo 原适配器不进入公开仓库，原本地资料目录和许可信息保留。
- `porting.md` 中的内核与 POSIX 历史移植坑缺少随包发布的完整版本与原始验证资料，仅作为调查线索维护，不能据此声称当前方案已验证。
- GDB、Shell 和 Armory 中的项目特例作为有条件的参考保留，不是通用默认值。
- `commit` 合并原 `git-commit`、`ecsd-commit`；`refine-requirements` 原名 `features-full`。名称变化不代表安装器会自动删除旧入口。
- `jj-performance-optimization`（原名 `performance-optimization`）、`jj-code-health`、`jj-competitor-parity` 与 `jj-product-excellence` 整理自外部工程与产品指南，已移除上游平台元数据与特定路径假设，改为手动触发并按本仓库规范整理。
- `jj-learn` 整理自 Antigravity 内置 `/learn` 经验沉淀流程，已移除单平台制品与路径假设，补充跨会话记忆归类、源仓库分发边界与先提案后写入约束，改为手动触发并按本仓库规范整理。
- `acoinfo-create-issure` 整理自 ecs_bugs 工作区的 Bug issue 文档模板与提单约定。
- `sylixos-skill-audit` 用于复盘近期 Antigravity 与 Claude Code 会话中 `sylixos`/`sydb` 的缺陷与低效环节，在优化前后执行定量 A/B 对比验证后同步更新 `sylixos` 技能。
- `sycc` 自 `sylixos` 拆分独立，维护纯 Rust 交叉编译工具集 `sycc`（`.sycc/config.toml`、命名多 Profile、分层只读依赖、`compile-db`、离线 ELF/ABI 校验及 Armory 打包发布）的用法与 ABI 边界。
- `colab-strata` 整理自 Google Colab + Strata 远程推理自动化环境实践，覆盖 Tailscale 用户态接入与隔离、MagicDNS 固定入口、关机双端零残留清理、远端 `pi` 同步及 NemoChonk 引擎边界，已剥离具体个人主机名、tailnet 后缀与本地路径。

Matt、飞书、Impeccable、Archify、shadcn 等第三方原版继续从原来源安装，不重复发布。`rag-smart-qa` 来源为本地 Hermes（AcoPilot 内置）技能库，不在本仓库维护，已安装的全局版本保留。

知识库原文和查询对比片段不进入公开仓库。资料查询方式以技能中的当前参考为准。
