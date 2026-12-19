# 来源与资料边界

个人技能整理自全局安装，以及 `_mksh`、`ecsd++`、`ecsd2`、`sbase`、`cmd_relic`、Node 等工作区中的自定义内容。

- `sylixos` 合并原 `ecs-docs`、`jsre-api`、`sylixos-usage`、`vsoa-docs`、`realevo-stream`、`sylixos-ext-skill`、`sylixos-gdb`、`sylixos-porting`、`armory-usage`。FTP/Telnet 脚本由原技能迁入，后续在本仓库维护。其中 RealEvo-Stream CLI（`rl-*`）、C/C++ 移植工作流与 Armory 打包发布边界整理自实际 SylixOS 移植实践与本机工具核对，已剥离项目特定路径与命名。
- 底层 SylixOS、ECS、JSRE、VSOA、Armory 手册，以及 RealEvo 原适配器不进入公开仓库，原本地资料目录和许可信息保留。
- `porting.md` 中的内核与 POSIX 历史移植坑缺少随包发布的完整版本与原始验证资料，仅作为调查线索维护，不能据此声称当前方案已验证。
- GDB、Shell 和 Armory 中的项目特例作为有条件的参考保留，不是通用默认值。
- `commit` 合并原 `git-commit`、`ecsd-commit`；`refine-requirements` 原名 `features-full`。名称变化不代表安装器会自动删除旧入口。
- `tech-docs` 原名 `evidence-first-docs`，起于昇腾 310B CRI/CDI 挂载手册的返工。这些经历提供写作线索，不构成通用措辞规则。
- `tech-docs`、`repo-docs` 与 `doc-review` 参考了 `deepseek-harness` 的文档分层、升级指南、决策记录生命周期与过程视角残留清理思路，以及 `pstack` 的文档模式和去 AI 味原则，均已去掉上游仓库耦合改写为通用技能。
- `performance-optimization` 整理自外部性能优化指南，已移除上游平台元数据并按本仓库规范整理。

Matt、飞书、Impeccable、Archify、shadcn 等第三方原版继续从原来源安装，不重复发布。`rag-smart-qa` 来源为本地 Hermes（AcoPilot 内置）技能库，不在本仓库维护，已安装的全局版本保留。

知识库原文和查询对比片段不进入公开仓库。资料查询方式以技能中的当前参考为准。
