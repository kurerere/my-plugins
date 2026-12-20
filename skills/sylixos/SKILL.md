---
name: sylixos
description: SylixOS 及 ECS、JSRE、VSOA、RealEvo-Stream、Armory 相关任务。覆盖板卡操作（arm64 与 x86-64 优先 sydb：自动匹配双架构 boardd、文件读写与精准 patch、板端 grep、校验传输、目录增量同步、ELF/ttinyShell 执行、串口代理、GDB/MI 与只读内核探针 kprobe；kprobe 经 insmod 安装，用完务必卸载；Telnet 与 FTP 脚本作为其余架构或受限场景备用）、AcoHub 与离线手册检索、C/C++ 项目创建与移植、RealEvo-Stream CLI（rl-project/rl-build/rl-package）、远程 GDB、FAT32 启动盘排查与 Armory 软件包检索安装、打包发布。
---

# SylixOS

先确认当前项目约定、目标配置与任务类型，再按需加载对应参考：

| 任务 | 参考 |
| --- | --- |
| 板卡操作、文件传输、目标 Shell 与串口代理（arm64/x86-64 优先 `sydb`，Telnet/FTP 备用） | [board.md](references/board.md) |
| `sydb` 完整子命令参数与只读内核探针（`kprobe`） | [sydb.md](references/sydb.md) |
| 文档与手册检索（AcoHub / 本地离线） | [docs.md](references/docs.md) |
| C/C++ 移植工作流、多架构适配、平台 API 与内核差异 | [porting.md](references/porting.md) |
| RealEvo-Stream 工程创建、构建检查与依赖管理（`rl-*`） | [realevo-stream.md](references/realevo-stream.md) |
| Armory 软件包检索、远端安装与打包发布 | [armory.md](references/armory.md) |
| 远程 GDB 调试（含 `sydb gdb` 快捷路径与手工流程） | [gdb.md](references/gdb.md) |
| SD 启动盘与 FAT32 启动失败排查 | [boot-media.md](references/boot-media.md) |

## 核心边界

- 以当前源码、SDK、配置和目标实测为准。历史线索与手册版本不替代当前证据。
- 操作限于已授权范围。不自行部署、发布、安装 SDK、扫网换板或修改全局配置。
- 远端超时代表结果未知。先只读检查目标状态再决定是否重试。
- 区分构建通过、传输完成、目标运行与回归覆盖，如实说明实测范围与未验证项。

## 路径约定

- `<SKILL_DIR>` 指本文件所在目录。`<SKILL_DIR>/scripts/sydb.py` 为 arm64 与 x86-64 板卡主用工具，对应预编译产物位于 `<SKILL_DIR>/bin/`（`boardd-arm64`、`boardd-x86_64`、`board_probe-arm64.ko`、`board_probe-x86_64.ko`）。`<SKILL_DIR>/scripts/telnet_runner.py`、`ftp_client.py`、`fat_check.py` 保留作为其他架构、`/tmp` 不可写、重启等待或 FAT32 排查脚本，完整参数见 `--help`。
- `<DATA_ROOT>` 取自环境变量 `AGENTS_SKILL_DATA_DIR`，未设置时默认为 `~/.agents/skill-data`。产品手册与本机 RealEvo 适配器位于该目录下，技能本身不含手册、SDK 或调试器。
