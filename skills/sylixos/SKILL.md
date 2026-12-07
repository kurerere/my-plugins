---
name: sylixos
description: SylixOS 及 ECS、JSRE、VSOA、RealEvo-Stream、Armory 相关任务：板卡操作、手册检索、程序移植、远程 GDB、启动盘排查与制品管理；按任务单跳加载对应参考。
---

# SylixOS

先确认当前项目约定、目标配置与任务类型，再按需加载下表参考（不串成固定流水线）：

| 任务 | 参考 |
| --- | --- |
| 板卡操作 / 文件传输 / 目标命令与脚本 | [board.md](references/board.md) |
| 文档与手册检索（AcoHub / 本地离线） | [docs.md](references/docs.md) |
| C/C++ 与运行时移植、平台差异 | [porting.md](references/porting.md) |
| 远程 GDB 调试 | [gdb.md](references/gdb.md) |
| SD 启动盘与 FAT32 启动失败排查 | [boot-media.md](references/boot-media.md) |
| Armory 制品管理 / RealEvo-Stream | [armory.md](references/armory.md)、[realevo-stream.md](references/realevo-stream.md) |

## 核心边界

- 以当前源码、SDK、配置和目标实测结果为准；历史经验与手册版本不替代当前证据。
- 操作限于已授权任务范围；不自行部署、发布、安装 SDK、切换目标或修改全局配置。
- 超时代表结果未知，先只读检查目标状态再决定是否重试。
- 区分构建通过、传输完成、目标运行与回归覆盖，如实报告实测范围与未验证项。

## 路径约定

- `<SKILL_DIR>`：本文件所在目录；随技能附带的 Telnet/FTP/FAT32 脚本位于 `<SKILL_DIR>/scripts/`（参数以 `--help` 为准）。
- `<DATA_ROOT>`：环境变量 `AGENTS_SKILL_DATA_DIR`，未设置时默认为 `~/.agents/skill-data`；产品手册与本机 RealEvo 适配器位于该目录下，技能本身不含手册、SDK 或调试器。
