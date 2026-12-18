---
name: sylixos
description: SylixOS 及 ECS、JSRE、VSOA、RealEvo-Stream、Armory 相关任务，覆盖板卡操作（Telnet、FTP、ttinyShell）、AcoHub 与离线手册检索、C/C++ 项目创建与移植、RealEvo-Stream CLI（rl-project/rl-build/rl-package）、远程 GDB、FAT32 启动盘排查与 Armory 软件包检索安装、打包发布。
---

# SylixOS

先确认当前项目约定、目标配置与任务类型，再按需加载对应参考：

| 任务 | 参考 |
| --- | --- |
| 板卡操作、文件传输、目标 Shell 与脚本 | [board.md](references/board.md) |
| 文档与手册检索（AcoHub / 本地离线） | [docs.md](references/docs.md) |
| C/C++ 移植工作流、多架构适配、平台 API 与内核差异 | [porting.md](references/porting.md) |
| RealEvo-Stream 工程创建、构建检查与依赖管理（`rl-*`） | [realevo-stream.md](references/realevo-stream.md) |
| Armory 软件包检索、远端安装与打包发布 | [armory.md](references/armory.md) |
| 远程 GDB 调试 | [gdb.md](references/gdb.md) |
| SD 启动盘与 FAT32 启动失败排查 | [boot-media.md](references/boot-media.md) |

## 核心边界

- 以当前源码、SDK、配置和目标实测为准。历史线索与手册版本不替代当前证据。
- 操作限于已授权范围。不自行部署、发布、安装 SDK、扫网换板或修改全局配置。
- 远端超时代表结果未知。先只读检查目标状态再决定是否重试。
- 区分构建通过、传输完成、目标运行与回归覆盖，如实说明实测范围与未验证项。

## 路径约定

- `<SKILL_DIR>` 指本文件所在目录。随技能附带的 Telnet、FTP、FAT32 脚本位于 `<SKILL_DIR>/scripts/`，完整参数见 `--help`。
- `<DATA_ROOT>` 取自环境变量 `AGENTS_SKILL_DATA_DIR`，未设置时默认为 `~/.agents/skill-data`。产品手册与本机 RealEvo 适配器位于该目录下，技能本身不含手册、SDK 或调试器。
