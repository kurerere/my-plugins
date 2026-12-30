# sydb CLI 参考

通用前置参数：

```bash
python3 <SKILL_DIR>/scripts/sydb.py [--board <ip>] [--port 23987] [--token <tok>] [--arch <arm64|x86_64>] [--workspace <id>] [--direct] [--json] <subcommand> ...
```

`--board`/`--token`/`--arch`/`--workspace`/`--direct`/`--json` 也可放在子命令后（`exec` / `proc spawn` 目标命令之后及 `--` 之后的参数不会提升，若 `--json` 出现在目标命令之后仍透传目标进程，`proc spawn` 会在 stderr 输出 `[sydb warning]`，`exec` 在失败或同时传了前置 `--json` 时输出 `[sydb hint]`）；`--port` 须放在子命令前以避免与 `net --port`、`gdb ... --port` 冲突。

## 子命令一览

### 生命周期与工作区
- `ping`：返回 `version`、`arch`、`pid`、`caps`、`caps_names`（含 `kprobe`/`kill_match`/`lease`/`read_many`/`forward`/`proc_ctrl`/`mem_info`）。
- `bootstrap [--force] [--idle-timeout 1800]`：按目标架构检查或强制重推 `boardd-{arm64,x86_64}` 至 `/tmp/.sydb/boardd`；本地二进制 SHA-256 变化时在 per-host 文件锁保护下自动升级——若远端持有活跃 `lease` 则延迟升级并保留旧 `boardd`（返回 `upgrade_deferred_by_lease: true`），否则先通过 FTP 上传 `.new` 暂存，优雅停旧后再在同一 Telnet 会话内通过 `ps` 与 `/proc/<pid>/cmdline` 二次核验，自动清理同路径的历史残留 `boardd` 孤儿进程（不误杀其他路径服务，返回 `cleaned_stale_pids`）并 `mv` 切换；启动时通过 `0</dev/null 1>/dev/null 2>/dev/null &` 在内核态 `ttinyShell` 层将主线程 `TCB_iTaskStd[0..2]` 重定向到 `/dev/null` 并保持 Telnet 会话直到 `probe_boardd` 就绪（配合 `boardd` 预占 stdio fd 与 `poll()` 遇 `POLLNVAL`/非 `EINTR` 错误退出保护，规避低延迟 LAN 竞态及 SylixOS 3.9.1+ Telnet 退出触发 `__telnetSessionExit` 清空进程 FD 表导致的 `Connection reset by peer` 与 `FIOSELECT` 刷屏）。同一板卡通过多个 IP（如 LAN 与 Tailscale）访问时自动发现并复用已有 token 状态文件（升级/强推时原子同步），避免双 IP 互杀 `boardd` 与绕过活跃 `lease`。`--idle-timeout` 设置空闲自退秒数（`0` 关闭）。
- `shutdown [--keep-files]`：若本机当前 IP 无状态文件但其他 IP 状态文件指向同一活着的 `boardd`，先复用 token 走优雅 `OP_SHUTDOWN` 并联动清理所有同 `(port, token)` 的别名状态文件与 `hostd` 缓存连接；停机前扫描 `/proc`（排除自身并经 `cmdline` 校验）清理同路径历史残留 `boardd` 孤儿进程（返回 `cleaned_stale_pids`），再有界等待进行中请求与关闭所有转发后退出；默认自动卸载 `board_probe.ko`、删除受管 `/tmp/sydb/*` 与 `/tmp/.sydb`（清理托管工作区时默认扫描 `/proc/<pid>/modules`，跳过存在活跃 ELF 映射的工作区并返回 `workspaces_skipped`/`skipped`/`warning`），传 `--keep-files` 仅停进程。若当前 `boardd` 已不可达或无凭据（`EACCES`），不重新拉起而是直接经 Telnet 扫描清理残留孤儿与本地 state。收尾直接执行 `shutdown`，切勿提前手动 `rm -r /tmp/.sydb`。
- `reboot [--wait-ready 60] [--power-cmd CMD | --serial HOST:PORT] [--idle-timeout 1800]`：直连执行重启（传 `--power-cmd` 走外部复位命令；传 `--serial HOST:PORT` 通过串口发送裸 `Ctrl-X`（`0x18`）触发热复位，`hostd` 运行时自动复用串口连接避免 `ser2net` 端口占用冲突；否则 boardd 可达时发 `sync`+`reboot`，不可达时走 Telnet），等待旧端口断开并确认 `new_pid != old_pid` 后刷新本地 state。
- `lease <status|acquire|renew|release> [--owner STR] [--id STR] [--note STR] [--ttl-ms 60000]`：纯内存态租约；有效期内阻止空闲自退，冲突时返回 `EBUSY` 与当前持有者信息。`boardd` 重启自动清空。
- `tmp create [ws_id]` / `tmp ls` / `tmp rm [ws_id] [--all] [--force]` / `tmp clean [--force]`：管理 `/tmp/sydb/<id>` 托管临时工作区；配合全局 `--workspace <id>` 时相对路径自动映射至该目录，绝对路径不变。`tmp rm`/`tmp clean` 默认扫描板端 `/proc/<pid>/modules`，若仍有进程映射该工作区下的 ELF/SO，会自动跳过删除、保留登记记录并返回 `workspaces_skipped`/`skipped`/`warning`（防止 ramfs 复用 `st_ino` 污染新上传 ELF）；确认需强删时传 `--force`。
- `daemon start | stop [--force] | status`：管理宿主侧 `hostd.sock` 池化守护；主连接被慢请求（如 `exec`/`shell`）占用时自动启用每板最多 4 条并发辅助连接以消除 `read`/`proc_status` 队头阻塞；仅对只读幂等请求（含 `read_many`）做重连重试并按总预算拆分单次尝试超时（默认 socket 超时 `30s`，可通过 `SYDB_TIMEOUT` 覆盖并透传给 `hostd`），不重放 `lease` 与写/执行/控制请求。`status` 返回 `active_rpcs`/`active_calls`；`stop` 在有在途 RPC 时默认拒绝停止并返回 `busy: true`（退出码 `1`，避免多会话共享 `hostd` 时误杀长任务），确需强停传 `--force`。CLI 断连、`stop --force` 或 `boardd shutdown` 会沿 `CLI -> hostd -> boardd` 传播取消并 `SIGKILL` 回收在途 `exec` 进程组。

### 文件、检索与追踪
- `stat <path...> [--crc32] [--sha256]`：批量查询存在性、类型、权限、大小、mtime 及可选摘要，返回 `{"count": N, "entries": [...]}` 对象格式。不存在的路径仍返回退出码 `0`，判存在性须检查各 `entries[i]["exists"]` 字段；仅对普通文件计算 `--crc32`/`--sha256`（非普通文件如 `/dev/container` 等字符设备跳过哈希），遇 SylixOS 独占设备 `stat` 返回 `EBUSY` 时自动回退 `lstat` 避免误报。
- `ls <path> [--depth 1] [--glob PAT]`：递归列出目录项。
- `read <path> [--offset N] [--len N] [--start-line N] [--end-line N] [--head N] [--tail N] [--max-bytes 262144] [--timeout SEC] [--retries 1]`：默认输出原始字节，`--json` 时按 UTF-8 替换解码。`--head N` 与 `--tail`/`--start-line`/`--end-line` 互斥；`--offset` 命中文件尾时板端零分配直接返回空响应，适合高频轮询。
- `read <path> --follow [--interval 0.5] [--cursor FILE] [--max-polls 0] [--max-bytes 262144] [--timeout SEC] [--retries 1]`：基于 `stat`+`read` 与头部 SHA-256 指纹增量续读，自动检测日志截断/轮转并重置游标；遇瞬时超时/断连按 `--retries` 自动重连恢复；直连运行，支持 `Ctrl-C` 退出。
- `grep <pattern> <path> [-i] [-C N] [--max-matches 200] [--glob PAT]`：板端字面子串检索（不支持 `-E` 或正则），支持单文件与递归目录。
- `write <path> [--data STR] [--from-file FILE] [--mode OCT] [--append] [--no-atomic]`：默认使用带线程安全唯一后缀的临时文件原子替换。
- `patch <path> --old STR --new STR [--all]`：精准替换文本，未命中返回非零错误。
- `rm <path...> [-r] [--timeout SEC]`、`mkdir <path...> [--mode 0755]`（默认递归创建父目录，等价 `mkdir -p`，支持一次传入多个路径）、`mv <src> <dst>`、`chmod <oct_mode> <path>`。大目录在慢盘（如 HDD/TPSFS）递归删除时传 `--timeout` 延长等待。

### 观测与取证
- `ps [--pid N] [--grep STR]`：批量读取 `/proc/<pid>/*`（优先 `OP_READ_MANY`），自动过滤 `/proc/self` 并脱敏 `cmdline` 中的 `--token`。列表模式省略 `fd_count`/`module_count`，仅 `--pid` 详情模式返回。
- `mem`：经 `boardd` 调用 `sysconf`（零 `LW_EVENT_CB`、无需 `kprobe`）查询 `page_size`、`phys`（`ALL-Physical` 总量与 `VMM-Physical` 空闲）和 `kern`（内核/系统堆）字节统计，并附带尽力读取 `/proc/kernel/objects`（含 `event`/`thread`/`msgqueue` 等用量）。当目标内核 `LW_CFG_MAX_EVENTS` 接近耗尽导致 `shell "free"` 报 `1503: Event full` 时，`mem` 与 `read /proc/<pid>/mem` 仍可正常工作（`event` 彻底占满时仅降级记录 `objects_error`）。
- `lsof <substr>`：按子串检索各进程 `filedesc` 与 `modules`，自动脱敏 `cmdline` 中的 `--token`。
- `net [--listen] [--port N]`：结构化解析 `netstat -a`（兼容 `--TCP--:` 空/`*` `KA` 列与 `--UDP--:` `LOCAL6`）。注意：SylixOS `netstat -a` 及 `sydb net --listen` 在容器内核下会漏显 `ecsd-cri` 等 IPv6/双栈已监听的 TCP 端口（如 `0.0.0.0:1113`），排查 gRPC 监听应通过端口直连或 CRI `Version` 请求确认，不要仅依赖 `sydb net --listen`。
- `snapshot --out <dir> [--pid N ...] [--log /path ...] [--with-kprobe]`：直连导出 `manifest.json`（含各子项 `ok`/`error`/字节上限）、`ps.json`、`net.json`、可选进程详情与日志 tail；自动脱敏 token/password 等敏感键与 cmdline 中的 `--token` 值。

### 传输与同步
- `put <local> <remote> [--mode OCT] [--verify] [--timeout 120]`：单流 256 KiB 分块写入，原子 rename，`--verify` 返回板端 SHA-256。
- `get <remote> <local> [--offset 0] [--len N] [--verify] [--timeout 120]`：支持区间读取与板端 SHA-256；失败时排空剩余帧确保长连接不失步。
- `sync <local_dir> <remote_dir> [--delete] [--timeout 120] [--batch-files 256]`：基于 size+CRC32 增量分批推送，保留可执行权限（如 `0755`）。远端目标目录不存在时跳过本地 CRC32 与 `OP_SYNC_CHECK` 直接推送，否则按 `512` 文件分片校验、按 `--batch-files`（默认 `256`）与 `8 MiB` 上限分批 `OP_PUT_BUNDLE` 传输；单文件超 `4 GiB` 自动回退 `put`；`--delete` 在 `OP_LIST` 触及 `4096` 条截断上限时自动逐层扫描兜底。
  - **大目录树最佳实践**：数千个以上小文件（如测试集源码树）首次冷部署到慢磁盘（如 HDD/TPSFS，单文件建写可达 `50~100ms`）时，优先在宿主机打 `.tar.gz` 单包，通过 `sydb put` 上传后在板端解压，后续局部改动再用 `sydb sync` 做增量同步；若确需直接 `sync` 大树，显式传足够大的 `--timeout`（如 `--timeout 600`）。

### 端口转发
- `forward -L <[bind:]local_port:target_host:target_port>`：前台正向转发（默认 `bind=127.0.0.1`），直连 `boardd` `OP_TCP_DIAL`，`Ctrl-C` 优雅停止。
- `forward -R <[bind:]remote_port:local_host:local_port>`：前台反向转发（默认 `bind=127.0.0.1`），由板端监听并经专用控制连接转回宿主机。
- `forward add <-L|-R> <spec>` / `forward ls` / `forward rm <id>`：交由 `hostd` 托管后台转发，`daemon stop` 时统一关闭。

### 进程与 Shell
- `exec [--cwd DIR] [--env K=V]... [--stack-size SIZE] [--timeout 30000] [--grep PAT] [-i] [--head N] [--tail N] [--max-bytes 262144] -- <argv...>`：独立进程组运行，超时自动清理整组子孙进程。`--stack-size` 指定栈大小（如 `2M`/`8M`），未指定时默认取 `max(当前 shstack, 256 KiB)`，不再受 `boardd` 线程 128 KiB 限制。`boardd` 管道排空层内置单流 4 MiB 捕获硬上限（调大 `--max-bytes` 亦不可突破），超限时置位 `stdout_truncated`/`stderr_truncated`；长批处理或需完整大输出/中途实时看输出改用 `proc spawn --log` + 分块 `read`（或 `read --follow --cursor`）。SylixOS 3.6.5 LTS 旧版 `/lib/libvpmpdm.so` 在传 `--env` 时易触发 `ptmalloc abort`；若仅需隔离测试新编 `.so`（避免改 `/lib`），直接将目标 `.so` 与可执行文件放在同一目录，利用 SylixOS 同目录优先加载机制替代 `LD_LIBRARY_PATH`。
- `shell <cmd> [--timeout 5000] [--grep PAT] [-i] [--head N] [--tail N] [--max-bytes 262144]`：超时上限 `300000 ms`，客户端 socket 超时随 `--timeout` 自动延长。单流管道捕获上限同 `exec` 为 4 MiB，超限时置位 `stdout_truncated`/`stderr_truncated`。底层走 SylixOS `ttinyShell`，不支持 `&&`、`||`、`;` 等 POSIX 复合命令串，需拆条执行（批处理请上传 `shfile` 或改用 `exec`）。裸 `help` 自动改走 `help *`（受限容器失败时自动回退）以避开 ttinyShell 分页提示 `Press <ENTER> to continue` 与未初始化 stdin 导致的截断/漏匹配；仍需避免其他依赖交互 stdin 的内建命令（如目标已存在且未加 `-f` 的 `cp`/`mv`、`fdisk`），文件操作优先用 `sydb` 原生 `mv`/`put`/`rm`。`LW_CFG_MAX_EVENTS` 耗尽时 `shell` 报 `1503: Event full`，改用 `mem` 或 `read /proc/...`。SylixOS 3.6.5 LTS 无 `dmesg` 内建命令，查内核 `printk` 改用 `kprobe load` + `kprobe log`（用后 `kprobe unload`）。
- `proc spawn [--cwd DIR] [--env K=V]... [--stack-size SIZE] [--log PATH] -- <argv...>`：指定 `--log` 时自动创建父目录，`--stack-size` 规则同 `exec`。
- `proc status [--pid N]`：不传 `--pid` 返回全部受管进程列表。`exec` 与 `proc status` 统一退出表示：未退出为 `-1`，信号终止统一为 `exit_code = 128 + signal`，并附带 `raw_status`（旧版 `boardd` 的 `exit_code=-1, signal=N` 会在客户端归一化为 `128 + N`）。在 SylixOS `LW_VPROC_EXIT_FORCE`（Go 运行时 `os_sylixos.go` 无条件开启）下，子线程响应 `SIGKILL` 会把 `VP_iExitSignal` 污染为 `9`；`boardd` 在非强杀路径对 `0x0900` 与 `0x0902..0x09FF` 自动还原真实退出码（`exit_code = raw_status & 0xFF`、`signal = 0`、`exit_status_recovered: true`），对与外部 `SIGKILL` 同码的 `0x0901` 保留 `137`/`signal=9` 并附 `vproc_sigkill_ambiguous: true`、`go_elf`、`warning` 提示（非 `--json` 的 `exec` 遇 Go `0x0901` 会在 stderr 输出 `[sydb warning]`；Go `SIGTERM` 也会被 `os_sylixos.go` `fixsigcode` 转为 `exit(1)` 从而呈现 `0x0901`）；同时对非主线程 `exit(N != 1)` 经 `sigqueue(SIGTERM, N)` 产生的 `0x0f00` 与 `0x0f02..0x0fFF` 对称还原真实退出码，保留 `0x0f01` 不掩盖外部 `kill -TERM`。
- `kill <pid> [--signal 15] [--match STR] [--pgroup]`（及 `proc kill`）：杀进程优先用此命令，避免混用 Linux `kill -9` 与 SylixOS `ttinyShell` `kill -n <sig>`。`--signal` 同时支持数字与不区分大小写的符号名（`HUP`/`INT`/`KILL`/`TERM`/`USR1`/`USR2`，可选 `SIG` 前缀），并按 SylixOS 编号映射（`SIGUSR1=30`、`SIGUSR2=31`，`10=SIGBUS`、`12=SIGUNUSED2`）；`boardd` 仅放行 `0, SIGHUP(1), SIGINT(2), SIGKILL(9), SIGTERM(15), SIGUSR1(30), SIGUSR2(31)`。传 `--match` 时校验 `/proc/<pid>/cmdline` 子串匹配后才发送信号并返回匹配到的 `cmd`；传 `--pgroup` 时按进程组发信号并拒绝命中 `boardd` 所在进程组；拒绝杀 `boardd` 自身。

### 串口代理
无需 `--board`，`hostd` 运行时直接调用 `send`/`tail` 会自动 attach（也可传 `--direct` 绕过 `hostd` 临时直连）。
- `serial attach <host:port>`：在 `hostd` 中建立常驻 Telnet 串口监听与 256 KiB 环形缓冲，断线自动重连并重置 IAC 状态机。
- `serial send <host:port> [text] [--wait "#"] [--timeout 3.0] [--raw]`：默认将 `\r\n` / `\r` 规范化为 `\n`。`--timeout > 0` 时若超时前收到 `0` 有效字节（含仅收到 ser2net Telnet IAC 协商），报错超时并返回非零退出码；仅需盲发不等待时传 `--timeout 0`。
- `serial reset <host:port> [--wait ""] [--timeout 3.0] [--raw]`：向串口发送单字节原始 `Ctrl-X`（`0x18`，不附带 `\r\n`）触发 SylixOS `tyLib` `OPT_MON_TRAP`（默认 `VQUIT=0x18`）中断路径热复位（`API_KernelReboot(LW_REBOOT_WARM)`，内核经 `t_except` 执行 `sync` 后热重启）；无需 `--board`、不依赖板端架构，适用于网络/Telnet/`ttinyShell` 卡死但串口中断仍响应的场景。`--timeout > 0` 时无有效返回或收到 `Can not reboot in container!`（容器控制台拒绝）或传显式 `--wait` 未命中时均报错返回非零；仅盲发传 `--timeout 0`。若目标硬死锁/关中断或关闭了 `OPT_MON_TRAP`，需回退硬件断电复位。
- `serial tail <host:port> [--lines 50] [--raw]`
- `serial status [host:port]`、`serial detach <host:port>`

### GDB/MI
- `gdb inspect --elf <local_elf> [--pid N | --exec <remote_bin>] [--port 0] [--break SYM] [--eval EXPR]... [--sysroot DIR] [--all-threads] [--max-frames N]`
- `gdb bt --elf <local_elf> [--pid N | --exec <remote_bin>] [--port 0] [--sysroot DIR] [--all-threads] [--max-frames N]`
- 全局 `--port` 为 `boardd` 端口，`gdb ... --port` 默认 `0`（避开已监听端口随机选取并重试最多 3 次）。
- `--all-threads` 逐线程执行 `-thread-select` + `flushregs` + `-stack-list-frames`（规避 SylixOS debug stub 寄存器缓存导致错栈），单线程失败降级记录 `error`。

### 内核探针（`board_probe-{arm64,x86_64}.ko`）

平时按需加载，不替代日常 `shell "free"`/`ps`/`aborts`；稳定性、崩溃或极低内存压测时保持内核干净。仅在 `shell` 无法覆盖的 4 类场景执行 `kprobe load`（用完即 `unload`）：(1) 查线程 `stack_size`/栈水位、阻塞状态与内核锁/安全计数（`kprobe threads`）；(2) 查时间窗口内 CPU 热点、缺页/VMM 异常与堆增长增量（`kprobe diff`）；(3) 崩溃/卡死地址反查内核符号（`kprobe sym`）；(4) 高频 JSON 自动化监控，或无串口时复现前预装采集内核日志环（`kprobe summary`/`log`，`kprobe log` 仅捕获加载后产生的日志，无法回溯加载前历史）。

- `kprobe load [--ko PATH]`：幂等检查 `ping()["caps"] & 1`，未加载时上传匹配的 `board_probe-{arm64,x86_64}.ko` 并 `insmod` 到 `/tmp/.sydb/board_probe.ko`（静态 `.bss` 缓冲，零堆分配）。
- `kprobe unload [--module board_probe.ko]`：幂等卸载并复检 `/dev/board_probe` 已注销；用毕务必卸载（`shutdown` 默认也会自动卸载）。
- `kprobe summary`：内核版本、CPU 核数、线程数、uptime/tick 频率、内核/系统堆与 VMM 统计（合并 `kersys` 堆配置下 `sheap.total` 为 `0` 属正常）。
- `kprobe threads [--pid N] [--blocked] [--no-stack] [--top N]`：遍历线程 TCB、CPU ticks/占用与栈水位。`stack_size`、`stack_used`、`stack_free` 单位均为字节；其中 `stack_used`/`stack_free` 由内核 `API_ThreadStackCheck` 扫描栈空闲填充标记得出，反映线程创建以来的历史栈使用高水位与剩余空间（无独立实时栈深字段；未开启 `LW_OPTION_THREAD_STK_CHK`、无权访问容器栈或传 `--no-stack` 时为 `0`）。
- `kprobe diff [--interval 3.0] [--top 20]`：直连连采两次 `summary`+`threads`+`log`，按板端 `uptime_ticks/tick_freq` 归一化计算增量，标记计数回退与日志丢包。
- `kprobe sym (--name SYM | --addr HEX)`：正向查符号地址或反向定位最近符号与偏移。
- `kprobe cpus`：返回各核 `is_up`、`is_idle`、`bogomips`。
- `kprobe log [--since N] [--max-bytes 32768]`：读取 64 KiB 内核日志环形缓冲。
