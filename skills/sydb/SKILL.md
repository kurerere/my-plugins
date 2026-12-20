---
name: sydb
description: 高速操作 SylixOS 开发板（arm64）：自动经 FTP/Telnet 零依赖拉起板端 boardd（/tmp/.sydb/boardd），通过带鉴权的二进制长连接执行文件读写、精准 patch、板端 grep、大文件校验传输（put/get）、目录增量同步（sync）、ELF 进程执行与后台托管、ttinyShell 内建命令、串口黑匣子代理（serial）及 GDB/MI 结构化调试（gdb inspect/bt）。不覆盖手册检索、RealEvo-Stream 工程构建、C/C++ 移植、Armory 打包或 FAT32 启动盘排查（这些使用 sylixos 技能）。
---

# sydb

`<SKILL_DIR>` 指本文件所在目录。入口脚本为 `<SKILL_DIR>/scripts/sydb.py`（仅依赖 Python 3 标准库），板端二进制为 `<SKILL_DIR>/bin/boardd-arm64`（仅依赖 `libvpmpdm.so` 与 `libcextern.so`，首次连接自动推送到 `/tmp/.sydb/boardd`；本地二进制 SHA-256 变化时自动停旧重推）。

完整参数与返回字段见 [cli.md](references/cli.md)。

## 环境变量与全局参数

- 目标板：`--board <ip>` 或 `SYDB_BOARD`；端口：`--port <port>`（默认 `23987`）或 `SYDB_PORT`；令牌：`--token` 或 `SYDB_TOKEN`（默认随机生成并缓存在 `~/.cache/sydb/boards/<ip>.json`）。
- 首次拉起凭据：`SYLIXOS_USER` / `SYLIXOS_PASSWORD`（默认 `root` / `root`）。
- 覆盖路径：`SYDB_BOARDD_BIN`、`SYDB_GDB`、`SYDB_SYSROOT`。
- 输出格式：加 `--json` 输出结构化 JSON。
- 长连接复用：执行 `sydb.py daemon start` 后，元数据/文件/执行/Shell/进程命令自动经本地 Unix Socket（`~/.cache/sydb/hostd.sock`）复用板端长连接；加 `--direct` 可强制直连。

## 高频命令

| 任务 | 命令 |
| --- | --- |
| 探活 / 拉起 / 停止 | `python3 <SKILL_DIR>/scripts/sydb.py --board <ip> ping` / `bootstrap --force` / `shutdown` |
| 状态与目录 | `stat <paths...> [--crc32] [--sha256]`、`ls <path> [--depth N] [--glob PAT]` |
| 按行读取与检索 | `read <path> [--start-line N --end-line M \| --tail N]`、`grep <pat> <path> [-i] [-C N] [--glob PAT]` |
| 写入与替换 | `write <path> (--data STR \| --from-file FILE) [--mode 0755] [--append]`、`patch <path> --old STR --new STR [--all]` |
| 大文件传输 | `put <local> <remote> [--mode 0755] [--verify]`、`get <remote> <local> [--offset N --len M] [--verify]` |
| 目录增量同步 | `sync <local_dir> <remote_dir> [--delete]` |
| 执行 ELF | `exec [--cwd DIR] [--env K=V] [--timeout MS] [--grep PAT] [--head N] [--tail N] -- <cmd> [args...]` |
| ttinyShell 内建 | `shell "<cmd>" [--timeout MS] [--grep PAT] [--head N] [--tail N]` |
| 后台进程 | `proc spawn [--cwd DIR] [--log PATH] -- <cmd> [args...]`、`proc status [--pid N]`、`proc kill <pid> [--signal 15]` |
| 串口黑匣子 | `serial attach <host:port>`、`serial send <host:port> "<cmd>"`、`serial tail <host:port> [--lines 50]`、`serial detach <host:port>` |
| GDB/MI 检查 | `gdb inspect --elf <local_elf> (--pid <pid> \| --exec <remote_bin>) [--port 23456] [--break SYM] [--eval EXPR]`、`gdb bt --elf <local_elf> (--pid <pid> \| --exec <remote_bin>)` |

## SylixOS 关键边界

- **`exec` 与 `shell` 分工**：`exec` 走 `posix_spawnp` + 非阻塞双管道（支持大 `stdin`/`stdout`/`stderr`、环境变量、工作目录与超时 `SIGKILL`），用于 `/bin/*` 和业务 ELF；`shell` 走 `API_TShellExecBgEx` 且串行加锁，仅用于 `ts`/`mems`/`dmesg`/`netstat` 等 ttinyShell 内建命令（不要用它跑可能挂死的长命令）。
- **端口冲突**：默认 `23987` 若被旧进程或孤儿进程占用，直接显式传 `--port <空闲端口>`，不要尝试杀内核孤儿线程。
- **GDB 探活禁令**：`debug` 是 ttinyShell 内建命令，`sydb` 会通过 `shell "netstat -a"` 解析 `--TCP LISTEN--` 等待端口就绪；切勿用 TCP 探测调试端口，否则会干扰远端 `debug` server 状态。
- **GDB 断开差异**：`--pid` 附加模式下 `-gdb-exit` 后目标进程继续存活；`--exec` 启动模式下断开会终止目标。
- **清理收尾**：调试或测试结束后及时删除远端临时目录与 `/tmp/.sydb`，并执行 `shutdown` 与 `daemon stop`。
