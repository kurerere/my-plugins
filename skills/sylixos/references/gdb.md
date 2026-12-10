# SylixOS 远程 GDB

## 环境与符号匹配

- 按当前项目配置确认架构、SDK、交叉 GDB、调试服务与端口；不默认 ARM64，不用主机原生 GDB 替代。
- 区分目标已部署文件与主机未剥离符号 ELF（同名不代表匹配），通过构建记录、Build ID 或代码段对齐核对；`sysroot` 与共享库路径取自当前目标库版本，不借用其他工作区。无调试信息时仅能做指令/寄存器级检查并注明限制。

## 目标端调试服务

目标命令执行见 [board.md](board.md)。先查 `help debug`、权限与监听状态；历史 `debug` 示意（以目标支持为准）：

```text
debug <BIND_ADDRESS>:<PORT> <TARGET_EXEC> [arguments...]
debug --attach <BIND_ADDRESS>:<PORT> <PID>
```

- 保持调试服务会话存活；目标绑定地址与主机连接地址分开确认，不连接通配地址。
- **禁止用测试 TCP 连接探测调试端口**：单连接调试服务会被探测连接占用；先在目标侧查监听状态，再用实际 GDB 直连。

## 主机连接与检查

按当前任务填写 `GDB`、`PROGRAM`、`SYSROOT`、`SOLIB_PATH`，用 `file` 校验目标 ELF 后启动交叉 GDB 加载 `PROGRAM`，按服务端类型选 `target remote` 或 `target extended-remote`：

```gdb
set pagination off
set sysroot <SYSROOT>
set solib-search-path <SOLIB_PATH>
set remotetimeout 5
target remote <TARGET_ADDRESS>:<PORT>
info threads
thread apply all bt full
info sharedlibrary
info registers
```

- 排查协议问题时可临时开 `set debug remote 1`，查完关闭。符号/共享库未完全加载时记录缺口。
- 非交互调用须设等待上限，超时后查本地 GDB、远端会话与目标状态，不重复拉起调试服务；结束时用 `detach`/断开，不用 `kill` 当清理命令。
