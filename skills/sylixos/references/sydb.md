# sydb CLI 参考

通用前置参数：

```bash
python3 <SKILL_DIR>/scripts/sydb.py [--board <ip>] [--port 23987] [--token <tok>] [--arch <arm64|x86_64>] [--workspace <id>] [--direct] [--json] <subcommand> ...
```

`--board`/`--token`/`--arch`/`--workspace`/`--direct`/`--json` 也可置于子命令后；`--port` 须置于子命令前（避免与 `net`/`gdb` 的 `--port` 冲突）。`exec`/`proc spawn` 目标命令或 `--` 之后的 `--json` 会透传给目标进程并输出 stderr 提示。

## 生命周期与工作区

- `ping`：返回 `version`、`arch`、`pid`、`caps`、`caps_names`、`instance_id`（每进程随机 32 位十六进制）。
- `bootstrap [--force] [--idle-timeout 1800]`：按架构检查或重推 `boardd-{arm64,x86_64}` 至 `/tmp/.sydb/boardd`。远端持有活跃 `lease` 时延迟升级并保留旧 `boardd`（`upgrade_deferred_by_lease: true`）；否则经 `.new` 暂存并清理同路径残留孤儿后切换。同板多 IP（如 LAN/Tailscale）自动发现并复用已有 token 状态，避免互杀与绕过 `lease`。`--idle-timeout 0` 关闭空闲自退。
- `shutdown [--keep-files]`：优雅停机并清理同路径残留孤儿及同 token 别名状态；默认卸载 `board_probe.ko`、删除 `/tmp/sydb/*` 与 `/tmp/.sydb`，但自动跳过 `/proc/<pid>/modules` 中仍有活跃 ELF 映射的工作区并告警。收尾直接执行 `shutdown`，勿提前手动 `rm -r /tmp/.sydb`。
- `reboot [--wait-ready 60] [--power-cmd CMD | --serial HOST:PORT] [--idle-timeout 1800]`：直连重启（`--serial` 发裸 `Ctrl-X`/`0x18` 热复位，`hostd` 运行时自动复用连接），优先以 `new_instance_id != old_instance_id` 判定新实例就绪（旧实例仍在线时不提前触发 `ensure_boardd`，兼容无 `instance_id` 的旧版 `boardd`），避免重启前后同 PID 误判超时或网络闪断误判已重启。
- `lease <status|acquire|renew|release> [--owner STR] [--id STR] [--note STR] [--ttl-ms 60000]`：纯内存态租约，有效期内阻止空闲自退；冲突返回 `EBUSY` 及持有者信息，`boardd` 重启清空。
- `tmp create [ws_id]` / `tmp ls` / `tmp rm [ws_id] [--all] [--force]` / `tmp clean [--force]`：管理 `/tmp/sydb/<id>`；配合 `--workspace <id>` 时相对路径映射至此。`rm`/`clean` 默认跳过存在活跃 ELF 映射的工作区并告警（防 ramfs 复用 `st_ino` 污染新 ELF），确需强删传 `--force`。进程刚正常退出的数毫秒内内核异步回收可能尚未卸完 `/proc/<pid>/modules`，立即 `tmp rm` 会返回 `workspaces_skipped > 0`；做零残留断言的调用方应对 `workspaces_skipped > 0` 做短退避重试（如 `50ms × 20`）后再判定泄露。
- `daemon start | stop [--force] | status`：管理宿主 `hostd.sock` 长连接池。仅对只读幂等请求重连重试（默认超时 `30s`，可由 `SYDB_TIMEOUT` 覆盖），不重放写/执行/控制与 `lease` 请求。`stop` 在有在途 RPC 时默认拒绝并返回 `busy: true`（退出码 `1`），确认无他人在跑才用 `--force`。断连、`stop --force` 或 `shutdown` 会沿链路 `SIGKILL` 回收在途 `exec` 进程组。

## 文件、检索与追踪

- `stat <path...> [--crc32] [--sha256]`：返回 `{"count": N, "entries": [...]}`。**不存在的路径仍返回退出码 `0`**，判存在性须检查 `entries[i]["exists"]`；仅普通文件计算摘要，独占设备 `EBUSY` 自动回退 `lstat`。
- `ls <path> [--depth 1] [--glob PAT]`：递归列出目录项。
- `read <path> [--offset N] [--len N] [--start-line N] [--end-line N] [--head N] [--tail N] [--max-bytes 262144] [--timeout SEC] [--retries 1]`：默认原始字节，`--json` 按 UTF-8 替换解码。`--head` 与 `--tail`/`--start-line`/`--end-line` 互斥。
- `read <path> --follow [--interval 0.5] [--cursor FILE] [--max-polls 0] [--max-bytes 262144] [--timeout SEC] [--retries 1]`：增量续读，自动检测截断/轮转并重置游标，直连运行支持 `Ctrl-C`。
- `grep <pattern> <path> [-i] [-C N] [--max-matches 200] [--glob PAT]`：**字面子串检索**（不支持 `-E` 或正则）。
- `write <path> [--data STR] [--from-file FILE] [--mode OCT] [--append] [--no-atomic]`：默认原子替换。
- `patch <path> --old STR --new STR [--all]`：精准替换文本，未命中返回非零。
- `rm <path...> [-r] [--timeout SEC]`、`mkdir <path...> [--mode 0755]`（默认递归等价 `mkdir -p`，支持多路径）、`mv <src> <dst>`、`chmod <oct_mode> <path>`。慢盘（HDD/TPSFS）删除大目录传 `--timeout`。

## 观测与取证

- `ps [--pid N] [--grep STR]`：自动脱敏 `--token`；`fd_count`/`module_count` 仅 `--pid` 详情模式返回。
- `mem`：零 `LW_EVENT_CB` 查询物理内存、内核/系统堆与尽力读取 `/proc/kernel/objects`。`LW_CFG_MAX_EVENTS` 耗尽致 `shell "free"` 报 `1503: Event full` 时，`mem` 与 `read /proc/<pid>/mem` 仍可用。
- `lsof <substr>`：检索进程 `filedesc` 与 `modules`，脱敏 `--token`。
- `net [--listen] [--port N]`：解析 `netstat -a`。**注意**：容器内核下会漏显 `ecsd-cri` 等 IPv6/双栈已监听 TCP 端口（如 `0.0.0.0:1113`），排查 gRPC 监听应通过端口直连或 CRI `Version` 确认。
- `snapshot --out <dir> [--pid N ...] [--log /path ...] [--with-kprobe]`：直连导出脱敏后的 `manifest.json`/`ps.json`/`net.json` 与可选进程详情/日志。

## 传输与同步

- `put <local> <remote> [--mode OCT] [--verify] [--timeout 120]`：分块写入并原子 rename，`--verify` 返回板端 SHA-256。
- `get <remote> <local> [--offset 0] [--len N] [--verify] [--timeout 120]`：支持区间读取与 `--verify`。
- `sync <local_dir> <remote_dir> [--delete] [--timeout 120] [--batch-files 256]`：增量分批同步并保留权限。**大目录树最佳实践**：数千小文件首次冷部署到慢盘（HDD/TPSFS）优先宿主机打 `.tar.gz` + `sydb put` + 板端解压，后续改动再 `sync`；直接 `sync` 传足够大的 `--timeout`（如 `600`）。

## 端口转发

- `forward -L <[bind:]local_port:target_host:target_port>` / `forward -R <[bind:]remote_port:local_host:local_port>`：前台转发（默认 `bind=127.0.0.1`），`Ctrl-C` 停止。
- `forward add <-L|-R> <spec>` / `forward ls` / `forward rm <id>`：交由 `hostd` 托管，`daemon stop` 统一关闭。

## 进程与 Shell

- `exec [--cwd DIR] [--env K=V]... [--stack-size SIZE] [--timeout 30000] [--grep PAT] [-i] [--head N] [--tail N] [--max-bytes 262144] -- <argv...>`：独立进程组执行，超时整组回收。`--stack-size` 未指定时默认取 `max(当前 shstack, 256 KiB)`。**单流捕获硬上限 4 MiB**（调大 `--max-bytes` 不可突破，超限置位 `stdout_truncated`/`stderr_truncated`）；大输出或需实时查看改用 `proc spawn --log` + 分块 `read`。SylixOS 3.6.5 LTS 旧版 `/lib/libvpmpdm.so` 传 `--env` 易触发 `ptmalloc abort`；仅隔离测试新 `.so` 时将其与可执行文件放同目录（同目录优先加载），替代 `LD_LIBRARY_PATH`。
- `shell <cmd> [--timeout 5000] [--grep PAT] [-i] [--head N] [--tail N] [--max-bytes 262144]`：超时上限 `300000 ms`，单流硬上限同样为 4 MiB。走 `ttinyShell`，不支持 `&&`/`||`/`;` 复合串，须拆条执行或改用 `exec`。裸 `help` 自动转 `help *` 防分页截断；仍须避免无 `-f` 的交互确认命令（如覆盖 `cp`/`mv`、`fdisk`）。`1503: Event full` 时改用 `mem`/`read /proc/...`；SylixOS 3.6.5 LTS 无 `dmesg`，查 `printk` 用 `kprobe load` + `kprobe log`（用毕 `unload`）。
- `proc spawn [--cwd DIR] [--env K=V]... [--stack-size SIZE] [--log PATH] -- <argv...>`：指定 `--log` 自动建父目录，`--stack-size` 规则同 `exec`。
- `proc status [--pid N]`：与 `exec` 统一退出码（未退出 `-1`，信号终止 `128 + signal`，附 `raw_status`）。`LW_VPROC_EXIT_FORCE`（Go 默认开启）下子线程 `SIGKILL` 污染退出状态时，自动还原 `0x0900`/`0x0902..0x09FF`（`exit_status_recovered: true`），对歧义 `0x0901` 保留 `137`/`signal=9` 并附 `vproc_sigkill_ambiguous`/`go_elf`/`warning`（Go `SIGTERM` 也会转呈 `0x0901`）；非主线程 `exit(N != 1)` 产生的 `0x0f00`/`0x0f02..0x0fFF` 对称还原真实退出码，保留 `0x0f01` 不掩盖外部 `SIGTERM`。
- `kill <pid> [--signal 15] [--match STR] [--pgroup]`（及 `proc kill`）：优先替代 `ttinyShell` `kill -n`。`--signal` 支持数字与符号名（可选 `SIG` 前缀），按 SylixOS 编号映射，仅放行 `0, SIGHUP(1), SIGINT(2), SIGKILL(9), SIGTERM(15), SIGUSR1(30), SIGUSR2(31)`。`--match` 校验 `cmdline` 子串，`--pgroup` 拒杀 `boardd` 自身进程组。

## 串口代理

无需 `--board`；`hostd` 运行时 `send`/`tail`/`reset` 自动 attach（`--direct` 临时直连）。
- `serial attach <host:port>` / `serial detach <host:port>` / `serial status [host:port]` / `serial tail <host:port> [--lines 50] [--raw]`
- `serial send <host:port> [text] [--wait "#"] [--timeout 3.0] [--raw]`：`--timeout > 0` 时收到 `0` 有效字节（含仅收到 Telnet IAC）报错返回非零；盲发传 `--timeout 0`。
- `serial reset <host:port> [--wait ""] [--timeout 3.0] [--raw]`：发单字节裸 `Ctrl-X`（`0x18`）触发热复位，不限板端架构。`--timeout > 0` 时无返回、收到 `Can not reboot in container!` 或未命中显式 `--wait` 均报错；目标硬死锁或关 `OPT_MON_TRAP` 时回退硬件断电。

## GDB/MI

- `gdb inspect --elf <local_elf> [--pid N | --exec <remote_bin>] [--port 0] [--break SYM] [--eval EXPR]... [--sysroot DIR] [--all-threads] [--max-frames N]`
- `gdb bt --elf <local_elf> [--pid N | --exec <remote_bin>] [--port 0] [--sysroot DIR] [--all-threads] [--max-frames N]`
- 全局 `--port` 为 `boardd` 端口，`gdb ... --port` 默认 `0`（自动避开占用端口）。`--all-threads` 逐线程执行 `flushregs`（规避 SylixOS debug stub 寄存器缓存错栈），单线程失败降级记录 `error`。

## 内核探针（`board_probe-{arm64,x86_64}.ko`）

平时不加载（尤其稳定性/崩溃/低内存压测时保持内核干净）；仅在 `shell` 无法覆盖的 4 类场景按需 `kprobe load`，用完即 `kprobe unload`：
1. 线程 `stack_size`/栈水位、阻塞与锁计数（`kprobe threads`）；
2. 时间窗口内 CPU 热点、缺页/VMM 异常与堆增长增量（`kprobe diff`）；
3. 崩溃/卡死地址反查内核符号（`kprobe sym`）；
4. 高频 JSON 监控或无串口时复现前预装采集内核日志环（`kprobe summary`/`log`；`log` 仅捕获加载后日志，无法回溯历史）。

- `kprobe load [--ko PATH]` / `kprobe unload [--module board_probe.ko]`：幂等装卸。
- `kprobe summary`（合并 `kersys` 堆配置下 `sheap.total == 0` 属正常）、`kprobe cpus`、`kprobe sym (--name SYM | --addr HEX)`、`kprobe diff [--interval 3.0] [--top 20]`、`kprobe log [--since N] [--max-bytes 32768]`。
- `kprobe threads [--pid N] [--blocked] [--no-stack] [--top N]`：`stack_size`/`stack_used`/`stack_free` 单位为字节，反映历史高水位（未开 `LW_OPTION_THREAD_STK_CHK`、无权访问容器栈或传 `--no-stack` 时为 `0`）。
