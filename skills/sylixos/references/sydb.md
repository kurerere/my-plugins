# sydb CLI 参考

通用前置参数：

```bash
python3 <SKILL_DIR>/scripts/sydb.py [--board <ip>] [--port 23987] [--token <tok>] [--arch <arm64|x86_64>] [--direct] [--json] <subcommand> ...
```

## 子命令一览

### 生命周期
- `ping`：返回 `version`、`arch`、`pid`、`caps`（若 `/dev/board_probe` 存在则 `caps` 置 bit0）。
- `bootstrap [--force]`：按目标架构检查或强制重推 `boardd-{arm64,x86_64}` 至 `/tmp/.sydb/boardd`。本地二进制 SHA-256 变化时即使不带 `--force` 也会自动停旧升级。
- `shutdown`：通知板端 `boardd` 优雅退出并清理本地缓存状态。
- `daemon start | stop | status`：管理宿主侧 Unix Socket 守护进程（`~/.cache/sydb/hostd.sock`），用于池化连接与常驻串口缓冲。

### 文件与检索
- `stat <path...> [--crc32] [--sha256]`：批量查询存在性、类型、权限、大小、mtime 及可选摘要。
- `ls <path> [--depth 1] [--glob PAT]`：递归列出目录项。
- `read <path> [--offset N] [--len N] [--start-line N] [--end-line N] [--tail N] [--max-bytes 262144]`：默认输出原始字节，`--json` 时按 UTF-8 替换解码。
- `grep <pattern> <path> [-i] [-C N] [--max-matches 200] [--glob PAT]`：板端检索，支持单文件与递归目录。
- `write <path> [--data STR] [--from-file FILE] [--mode OCT] [--append] [--no-atomic]`：默认使用带线程安全唯一后缀的临时文件原子替换。
- `patch <path> --old STR --new STR [--all]`：精准替换文本，未命中返回非零错误。
- `rm <path...> [-r]`、`mkdir <path> [--mode 0755]`、`mv <src> <dst>`、`chmod <oct_mode> <path>`。

### 传输与同步
- `put <local> <remote> [--mode OCT] [--verify]`：单流 256 KiB 分块写入，原子 rename，`--verify` 返回板端 SHA-256。
- `get <remote> <local> [--offset 0] [--len N] [--verify]`：支持区间读取与板端 SHA-256；失败时会排空剩余帧确保长连接不失步。
- `sync <local_dir> <remote_dir> [--delete]`：基于 size+CRC32 增量打包推送，保留可执行权限（如 `0755`）；`--delete` 会清理远端不在本地清单中的多余文件。

### 进程与 Shell
- `exec [--cwd DIR] [--env K=V]... [--timeout 30000] [--grep PAT] [-i] [--head N] [--tail N] [--max-bytes 262144] -- <argv...>`
- `shell <cmd> [--timeout 5000] [--grep PAT] [-i] [--head N] [--tail N] [--max-bytes 262144]`
- `proc spawn [--cwd DIR] [--env K=V]... [--log PATH] -- <argv...>`：指定 `--log` 时自动创建父目录。
- `proc status [--pid N]`：不传 `--pid` 返回全部受管进程列表，含已自然退出进程的 `exit_code`。
- `proc kill <pid> [--signal 15]`

### 串口代理
- `serial attach <host:port>`：在 `hostd` 中建立常驻 Telnet 串口监听与 256 KiB 环形缓冲，断线自动重连并重置 IAC 状态机。
- `serial send <host:port> [text] [--wait "#"] [--timeout 3.0] [--raw]`：默认将 `\r\n` / `\r` 规范化为 `\n`。
- `serial tail <host:port> [--lines 50] [--raw]`
- `serial status [host:port]`、`serial detach <host:port>`

### GDB/MI
- `gdb inspect --elf <local_elf> [--pid N | --exec <remote_bin>] [--port 23456] [--break SYM] [--eval EXPR]... [--sysroot DIR]`
- `gdb bt --elf <local_elf> [--pid N | --exec <remote_bin>] [--port 23456] [--sysroot DIR]`
- 注意全局 `--port` 为 `boardd` 端口，`gdb ... --port` 为调试服务端口，两者独立互不覆盖。
- SylixOS 上无缓冲 MI 读取修复后，`gdb inspect` 端到端实测中位数约 `1.6 s`（含启动 `debug`、`-target-select`、断点命中与表达式求值）。

### 内核探针（`board_probe-{arm64,x86_64}.ko`）
- `kprobe load [--ko PATH]`：幂等检查 `ping()["caps"] & 1`，未加载时按目标架构上传匹配的 `board_probe-{arm64,x86_64}.ko` 并通过 `insmod` 安装到 `/tmp/.sydb/board_probe.ko`。模块采用静态 `.bss` 缓冲，零动态堆分配。
- `kprobe unload [--module board_probe.ko]`：幂等检查 `ping()["caps"] & 1`，已加载时执行 `rmmod <module>` 卸载并复检 `/dev/board_probe` 已注销。**使用 `kprobe` 完毕后务必执行卸载，不要将探针模块长期留在目标板上**；卸载前确保没有其他命令正在打开 `/dev/board_probe`。
- `kprobe summary`：返回内核版本、CPU 核数、线程数、uptime/tick 频率、内核/系统堆与 VMM 物理内存及缺页统计（合并 `kersys` 堆配置下 `sheap.total` 为 `0` 属正常现象）。
- `kprobe threads [--pid N] [--blocked] [--no-stack] [--top N]`：遍历线程 TCB、CPU ticks/占用与栈水位（`stack_used`/`stack_free`）。
- `kprobe sym (--name SYM | --addr HEX)`：正向查符号地址或反向定位最近符号与偏移。
- `kprobe cpus`：返回各核 `is_up`、`is_idle`、`bogomips`。
- `kprobe log [--since N] [--max-bytes 32768]`：读取通过 `API_LogFdAdd` 挂载到 `/dev/board_probe` 的 64 KiB 内核日志环形缓冲。
