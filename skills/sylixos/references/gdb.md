# SylixOS 远程 GDB

## 环境与符号匹配

- 按当前项目配置确认架构、SDK、交叉 GDB、调试服务与端口，不用主机原生 GDB 替代。
- 区分目标已部署文件与主机未剥离符号 ELF（同名不代表匹配），通过构建记录、Build ID 或代码段对齐核对；`sysroot` 与共享库路径取自当前目标库版本。

## 快捷路径：`sydb gdb`（arm64 与 x86-64）

优先使用 `sydb.py gdb inspect` 或 `gdb bt`（参数、`--port` 区分与 `--all-threads` `flushregs` 行为见 [sydb.md](sydb.md)）：

```bash
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> gdb inspect --elf ./app_unstripped --pid <PID> --break main --eval g_counter
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> gdb bt --elf ./app_unstripped --pid <PID> --all-threads --max-frames 16
```

- `--pid` 附加模式下以 `-gdb-exit` 退出后目标继续存活（SylixOS 不支持 `-target-detach`）；`--exec` 启动模式下断开会终止目标。

## 手工备用流程（其他架构或长交互调试）

命令执行见 [board.md](board.md)。先查 `help debug` 与监听状态：

```text
debug <BIND_ADDRESS>:<PORT> <TARGET_EXEC> [arguments...]
debug --attach <BIND_ADDRESS>:<PORT> <PID>
```

- 保持调试服务会话存活；目标绑定地址与主机连接地址分开确认，不连接通配地址。
- **禁止用测试 TCP 连接探测调试端口**：单连接调试服务会被探测连接占用。先在目标侧查监听状态，再用 GDB 直连。

## 主机连接与退出

```gdb
set pagination off
set sysroot <SYSROOT>
set solib-search-path <SOLIB_PATH>
set remotetimeout 5
target remote <TARGET_ADDRESS>:<PORT>
```

- 符号或共享库未完全加载时记录缺口。非交互调用设等待上限；超时后先查本地 GDB 与远端状态，勿重复拉起调试服务。结束用 `detach` 或断开，勿用 `kill` 当清理。
