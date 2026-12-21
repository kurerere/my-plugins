# SylixOS 远程 GDB

## 环境与符号匹配

- 按当前项目配置确认架构、SDK、交叉 GDB、调试服务与端口。不默认 ARM64，不用主机原生 GDB 替代。
- 区分目标已部署文件与主机未剥离符号 ELF（同名不代表匹配），通过构建记录、Build ID 或代码段对齐核对。`sysroot` 与共享库路径取自当前目标库版本，不借用其他工作区。无调试信息时仅能做指令和寄存器级检查并注明限制。

## 快捷路径：`sydb gdb`（arm64 与 x86-64）

arm64 与 x86-64 目标板优先使用 `sydb.py gdb inspect` 或 `gdb bt`。工具会按目标架构自动选择对应交叉 GDB 与 sysroot，通过 ttinyShell 启动 `debug`、解析 `netstat -a` 的 `--TCP LISTEN--` 等待端口就绪，并以 MI2 无缓冲模式抓取线程、栈回溯与表达式值（`10.12.8.189` 实测中位数约 `1.6 s`）。完整参数见 [sydb.md](sydb.md)。

```bash
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> gdb inspect --elf ./app_unstripped --pid <PID> --break main --eval g_counter
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> gdb bt --elf ./app_unstripped --pid <PID> --all-threads --max-frames 16
```

- 全局 `--port` 是 `boardd` 端口，`gdb ... --port` 是调试服务端口（默认 `0`，自动避开占用端口并重试）。
- `--all-threads` 内置在 `-thread-select <id>` 后执行 `flushregs`，避免 SylixOS debug stub 寄存器缓存导致多线程返回错栈；单线程失败降级记录 `error`。
- `--pid` 附加模式下以 `-gdb-exit` 退出后目标继续存活（SylixOS 不支持 `-target-detach`）；`--exec` 启动模式下断开会终止目标。

## 手工备用流程（其他架构或长交互调试）

目标命令执行见 [board.md](board.md)。先查 `help debug`、权限与监听状态。历史 `debug` 示意（以目标支持为准）：

```text
debug <BIND_ADDRESS>:<PORT> <TARGET_EXEC> [arguments...]
debug --attach <BIND_ADDRESS>:<PORT> <PID>
```

- 保持调试服务会话存活。目标绑定地址与主机连接地址分开确认，不连接通配地址。
- 禁止用测试 TCP 连接探测调试端口。单连接调试服务会被探测连接占用。先在目标侧查监听状态，再用实际 GDB 直连。

## 主机连接与退出

用 `file` 校验目标 ELF 后启动交叉 GDB 加载未剥离符号程序，按服务端类型选用 `target remote` 或 `target extended-remote`：

```gdb
set pagination off
set sysroot <SYSROOT>
set solib-search-path <SOLIB_PATH>
set remotetimeout 5
target remote <TARGET_ADDRESS>:<PORT>
```

- 符号或共享库未完全加载时记录缺口。
- 非交互调用须设等待上限。超时后检查本地 GDB、远端会话与目标状态，不重复拉起调试服务。结束时用 `detach` 或断开连接，不用 `kill` 当清理命令。
