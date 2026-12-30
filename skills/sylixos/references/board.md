# 板卡操作、文件传输与目标 Shell

## 目标与凭据

- 目标 IP、端口与测试约定取自当前项目或用户，项目有目标测试指南时先读。缺失主机或超时时只排查当前目标，绝不扫描网络或因失败换板。
- 默认凭据为 `root` / `root`，仅在用户声明已改凭据或明确认证失败时询问。密码不写入命令行、日志或报告。

## 首选路径：`sydb.py`（arm64 与 x86-64）

arm64 与 x86-64 目标板默认优先使用 `<SKILL_DIR>/scripts/sydb.py`（仅依赖 Python 3 标准库）。首次连接自动通过 Telnet 读取 `/proc/cpuinfo` 识别架构，再通过 FTP 上传匹配的 `<SKILL_DIR>/bin/boardd-{arm64,x86_64}` 至 `/tmp/.sydb/boardd` 并拉起带鉴权的二进制长连接，本地二进制 SHA-256 变化时自动停旧重推。完整参数见 [sydb.md](sydb.md)。

- **连接复用与环境**：执行 `sydb.py daemon start` 后，元数据、文件、执行、Shell、进程与 `kprobe` 命令经 `~/.cache/sydb/hostd.sock` 复用长连接（主连接忙碌时自动启用辅助并发连接池），`--arch <arm64|x86_64>` 可跳过自动识别，`--direct` 强制直连，`--json` 输出结构化结果。可用 `SYDB_BOARD`、`SYDB_PORT`（默认 `23987`）、`SYDB_TIMEOUT`（默认 `30` 秒）、`SYDB_ARCH`、`SYDB_BOARDD_BIN`、`SYDB_KPROBE_KO`、`SYDB_GDB`、`SYDB_SYSROOT` 覆盖默认值。
- **高频用法**：

```bash
python3 <SKILL_DIR>/scripts/sydb.py daemon start
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> ping
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> ps --grep node
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> mem
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> lsof ipc.sock
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> net --listen --port 23987
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> read /tmp/app.log --tail 50
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> read /tmp/app.log --follow --cursor /tmp/app.cursor
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> grep "error" /tmp/app.log -i -C 2
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> patch /tmp/cfg.ini --old "8080" --new "9090"
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> put --verify local.bin /tmp/remote.bin
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> sync ./dist /tmp/dist --delete
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> exec --cwd /tmp --stack-size 2M --timeout 5000 -- /tmp/app --version
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> shell "ts" --head 20
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> kill <PID> --signal 30 --match app
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> kill <PID> --pgroup
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> lease acquire --owner dev --ttl-ms 60000
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> snapshot --out ./snap --pid <PID> --log /tmp/app.log --with-kprobe
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> forward -L 18080:127.0.0.1:80
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> reboot --wait-ready 60
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> reboot --serial <SERIAL_HOST:PORT> --wait-ready 60
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> kprobe load
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> kprobe diff --interval 3.0 --top 20
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> kprobe unload
python3 <SKILL_DIR>/scripts/sydb.py serial send <SERIAL_HOST:PORT> "ps"
python3 <SKILL_DIR>/scripts/sydb.py serial reset <SERIAL_HOST:PORT>
python3 <SKILL_DIR>/scripts/sydb.py serial attach <SERIAL_HOST:PORT>
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> shutdown
```

- **关键边界**：
  - `exec` 走 `posix_spawnp` 加非阻塞双管道，支持环境变量、工作目录、大流量读写和超时 `SIGKILL`，用于 `/bin/*` 与业务 ELF。`shell` 走 `API_TShellExecBgEx` 且串行加锁，仅用于 `ts`/`mems`/`dmesg`/`netstat` 等 ttinyShell 内建命令（SylixOS 3.6.5 LTS 无 `dmesg`，返回 `command not found`，查内核 `printk` 日志需用 `kprobe load` + `kprobe log`，用完即 `kprobe unload`）。
  - 短命令用 `exec`（独立进程组，超时整组回收，支持 `--stack-size`）；长批处理或需实时看日志用 `proc spawn --log` + `read --follow --cursor` + `kill --pgroup`。
  - 日常一次性状态查看直接用 `ps`/`net`/`shell`，平时不主动加载 `kprobe`（尤其在稳定性/崩溃/低内存压测时保持内核干净）；仅在查线程栈大小与水位/阻塞/锁计数（`threads`）、窗口 CPU/VMM/堆增量（`diff`）、崩溃地址反查符号（`sym`）或自动化 JSON 采集/无串口预装抓内核日志环（`summary`/`log`）时按需 `kprobe load`，用完即 `unload`。
  - 默认端口 `23987` 若被旧进程或孤儿进程占用，直接显式传 `--port <空闲端口>`。
  - **`board_probe.ko` 与临时资源生命周期**：`boardd` 支持 `--idle-timeout`（默认 `1800s`）空闲自退并自动卸载 `board_probe.ko`、清理托管工作区 `/tmp/sydb` 与 `/tmp/.sydb`（`tmp rm`/`tmp clean`/`shutdown`/`--idle-timeout` 默认扫描 `/proc/<pid>/modules`，跳过存在活跃 ELF 映射的工作区并告警，`tmp rm`/`tmp clean` 传 `--force` 可强删）；有效 `lease` 期内阻止空闲自退。任务结束仍建议主动执行 `shutdown`（仅保留现场时传 `--keep-files`）与 `daemon stop`（多会话共享 `hostd` 且有在途 RPC 时默认拒绝并提示 `busy: true`，仅确认无他人在跑时才用 `daemon stop --force`；断连、`stop --force` 或 `shutdown` 会自动 `SIGKILL` 回收在途 `exec` 进程组）。手动卸载 `kprobe` 前确保无打开 `/dev/board_probe` 的操作。
  - **SylixOS 信号差异**：`SIGUSR1=30`、`SIGUSR2=31`（`10=SIGBUS`、`12=SIGUNUSED2`），勿按 Linux 编号传 `10`/`12`；`sydb kill --signal` 支持数字与符号名（`HUP`/`INT`/`KILL`/`TERM`/`USR1`/`USR2`，可选 `SIG` 前缀，自动按 SylixOS 编号映射）。
  - **高频防坑**：`stat` 返回 `{"count": N, "entries": [...]}` 对象格式，查不存在路径仍返回退出码 `0`（须检查 `entries[i]["exists"]` 字段），仅对普通文件计算摘要、遇独占设备 `EBUSY` 自动回退 `lstat`；`mkdir` 默认递归且支持多路径；`grep` 为板端字面子串匹配（不支持 `-E`/正则）；`read` 支持 `--head N`/`--tail N`/`--timeout`/`--retries`（配合 `hostd` 并发辅助连接池与重试预算拆分，避免长跑流式轮询超时）；数千小文件首次冷部署到 HDD/TPSFS 优先本机打 `.tar.gz` + `sydb put` + 板端解压，后续增量改动再走 `sydb sync`（已支持分批推送与 `--timeout`/`--batch-files`），慢盘删除大目录传 `rm -r --timeout`；`net --listen`（底层 `netstat -a`）在容器内核下会漏显 `ecsd-cri` 等 IPv6/双栈已监听端口（如 `0.0.0.0:1113`），排查 gRPC 监听须通过端口直连或 CRI `Version` 请求确认；`LW_CFG_MAX_EVENTS` 临近耗尽致 `shell` 报 `1503: Event full` 时改用 `mem`（零 `event` 查内存与 `/proc/kernel/objects`）或 `read /proc/<pid>/mem`；`shell` 底层走 SylixOS `ttinyShell`，不支持 `&&`/`||`/`;` 等复合命令串（需拆条执行或改用 `exec`），裸 `help` 已自动转 `help *` 防分页截断，仍应避免无 `-f` 交互确认的 `cp`/`mv` 等内建命令；`sh`/`echo`/`true`/`false`/`sleep` 在 SylixOS 为 `ttinyShell` 内建命令而非独立 ELF，`sydb exec` 或 `posix_spawn` 测试勿直接调用，应先核实 `/usr/bin`、`/bin`、`/usr/local/bin` 实有二进制；多线程并发 `abort()`/`SIGKILL` 偶发残留不可杀进程（`STAT=SEM, SAFE=YES`）时，`sydb` 托管清理已默认扫描 `/proc/<pid>/modules` 跳过活跃 ELF 映射工作区并告警（手动清理非托管 `/tmp`（ramfs）ELF 前仍先用 `ps`/`lsof` 确认无存活进程映射，若仍被映射则保留原文件不删或重启清零，避免 ramfs 复用 `st_ino` 命中 `LW_LD_VMSAFE_SHARE` 导致新上传 ELF 错映射旧代码页）；`--board`/`--token`/`--arch`/`--workspace`/`--direct`/`--json` 可置于子命令前后（`--port` 仍须置于子命令前以区分 `net`/`gdb`；`--json` 若置于 `--`/目标命令之后会透传目标进程并触发 stderr 提示）；`exec` 与 `proc status` 统一退出码（信号终止 `128+sig`），Go 等 `LW_VPROC_EXIT_FORCE` 程序被子线程 `SIGKILL` 污染时自动还原 `0x0900`/`0x0902..0x09FF` 并对歧义 `0x0901` 附告警，非主线程 `exit(N != 1)` 产生的 `0x0f00`/`0x0f02..0x0fFF` 也自动还原真实退出码并保留 `0x0f01`；`serial` 无需 `--board`，`hostd` 运行时 `serial send`/`tail`/`reset` 自动 attach，`serial send` 在超时内仅收到 Telnet IAC 而无有效输出字节时返回非零错误；网络或 Shell 卡死但串口中断仍响应时可用 `serial reset <HOST:PORT>` 或 `reboot --serial <HOST:PORT>` 发送裸 `Ctrl-X`（`0x18`）热复位（不限板端架构，容器控制台会拒绝报错；仅串口无响应时回退硬件断电）；`bootstrap` 自动升级遇活跃 `lease` 会延迟保留旧 `boardd`，否则先传 `.new`、清理同路径历史残留 `boardd` 孤儿进程后再切换，并通过 `0</dev/null 1>/dev/null 2>/dev/null &` 脱离 Telnet PTY 且保持会话至 `probe_boardd` 就绪（配合 `poll()` 异常退出保护，规避低延迟 LAN 竞态与 SylixOS 3.9.1+ `__telnetSessionExit` 清空 FD 表）；同板多 IP（如 LAN/Tailscale）自动复用并同步 token 状态文件，避免互杀与绕过 `lease`；杀进程优先 `sydb kill`（支持数字与符号信号名，避免记错 `ttinyShell` `kill -n` 语法）；收尾直接 `shutdown`（会自动清理同路径历史残留 `boardd` 孤儿进程及同 token 别名状态，勿提前手动 `rm -r /tmp/.sydb`）。

## 备用路径：`telnet_runner.py` 与 `ftp_client.py`

以下场景回退使用备用脚本：目标不是 arm64 或 x86-64 架构、`/tmp` 不可写、`boardd` 无法拉起或认证异常、重启后需要 `--wait-ready` 等待恢复，或需要极简原始 Telnet 交互。

完整参数见各脚本 `--help`。`ftp_client.py` 的全局选项（如 `--port`、`--timeout`、`-u`）必须放在 `<IP>` 之前；`telnet_runner.py` 兼容将选项放在 `<IP>` 之后（如 `<IP> -c ... --timeout 60`，但位置命令后勿再跟脚本选项，否则会并入远端命令）。

### `telnet_runner.py`

- **单会话合并执行**：连续只读检查或部署准备优先用多个 `-c` 合并到同一次调用以减少登录开销；多条 `-c` 默认不输出分段头以保持 stdout 纯净，需区分各命令输出时传 `--headers`（`--no-headers` 显式关闭）。遇 Shell 报错默认中止并返回 `3`；需继续执行后续 `-c` 且仍返回 `3` 时传 `--continue-on-error`，仅忽略非致命报错返回 `0` 传 `--no-fail-on-shell-error`。
- **语法与管道边界**：默认 `--shell ttinyshell` 在本地拦截控制字符与 `&&`/`||`/`;`/单引号/`2>&1` 等非 ttinyShell 语法，但放行 `@sylixos/binutils` 的 `pipe ... | ...` 管道（普通命令仍禁止直接用 `|`）。仅目标确认运行 POSIX Shell 或已核实语法且确需直接传行尾 `&`/`^` 时传 `--raw`（更推荐上传 `shfile`）。
- **输出收敛与本地过滤**：CLI 默认剔除 ANSI 转义、折叠 `\r` 进度覆盖行，并将 stdout 限制在 `200` 行 / `16 KiB`（超限按首尾截断，完整输出自动落盘至本机临时文件或 `--output` 路径）。需完整 stdout 时传 `--full`（`--raw-output` 同时关闭清洗）；ttinyShell 无原生管道时，用 `--grep`（`-i` 忽略大小写）、`--head`、`--tail` 在本机过滤（与 `--stream` 互斥）。
- **超时、就绪与退出码**：`0` 仅表示识别到提示符，不代表远端语义成功；`1` 为参数、本地校验、断连或接收错误；`2` 为超时（`-t/--timeout` 总超时或 `--idle-timeout` 无字节空闲快速失败，用于挂起/交互命令），均不停止远端进程，结果未知时先只读排查；`3` 为检测到常见 Shell 报错。重启后等待恢复用 `--wait-ready`。

### `ftp_client.py`

- 读、写与建目录遇暂时性网络错误或 `4xx` 最多重试 3 次。`delete`、`rmdir` 与 `rmtree` 仅执行 1 次，中断后须先查剩余内容。
- SylixOS FTP 中 `DELE` 返回 `257` 而非标准 `250`（脚本接受任意 `2xx`，自写 `ftplib` 勿直接调用 `delete()` 或 `rmd()`）。`NLST` 返回 `550` 可能是空目录（脚本通过 `CWD` 加 `LIST` 判别）。

## 高频部署示例

```bash
python3 <SKILL_DIR>/scripts/ftp_client.py <IP> upload --mkdir --replace --verify build/app /apps/app
python3 <SKILL_DIR>/scripts/telnet_runner.py <IP> -c "chmod 755 /apps/app" -c "/apps/app --version"
python3 <SKILL_DIR>/scripts/telnet_runner.py <IP> -c "cat /proc/version" -c "ls /apps" --continue-on-error
python3 <SKILL_DIR>/scripts/telnet_runner.py <IP> -c "cat /apps/app.log" --grep "err|warn" -i --tail 50
python3 <SKILL_DIR>/scripts/telnet_runner.py <IP> --idle-timeout 5 -c "pipe cat /proc/meminfo | head -n 20"
python3 <SKILL_DIR>/scripts/telnet_runner.py <IP> -c "sync" -c "reboot"
python3 <SKILL_DIR>/scripts/telnet_runner.py --wait-ready 60 <IP> "cat /proc/version"
```

- 多行脚本与数据文件在本机生成后用 FTP 上传，再单行传绝对路径执行。勿用 here-doc 或 `node -e` 写多行内容。
- 断线后仍需保留完整输出时，按目标后台机制运行并在末尾加 `8>/绝对路径/out.txt`（上传 `shfile` 或核实语法后传 `--raw`），事后 FTP 下载。
- 加载器报缺库时先查路径、依赖、符号与版本，勿盲目重传。`chmod`、`kill`、`gzip`、`env`、`ll` 的实际行为以目标 `help <cmd>` 为准。
- 目标缺少常用命令行工具时可直接考虑通过 Armory 安装 `@sylixos/binutils`（缺少其他依赖库或工具时用 `armory search` 检索），步骤与非交互参数见 [armory.md](armory.md)。

## ttinyShell 语法速查

| 语法点 | ttinyShell 规则与边界 |
| --- | --- |
| 引号与禁用写法 | 含空格参数用双引号 `"..."`。勿默认使用单引号 `'`、`&&`、`||`、`;`、`$(...)`、反引号、通配符或 `sh -c`；普通命令勿直接用 `|`（安装 `@sylixos/binutils` 后可用 `pipe ... | ...`） |
| 变量与环境 | 支持 `${VAR}` 展开与 `NAME=val`（区分系统与进程环境）。不支持 `$?`、`$!`、位置参数与算术展开 |
| 重定向 | 支持 `>file`、`1>file`、`2>file`、`8>file`（合并 stdout 与 stderr，3.6.5 和 3.9.0 实测可用，`2>&1` 报 `can not process redirect`）、`>>`、`0<file`。须置于行尾且符号与文件名间无空格，多重重定向可能仅生效最后一项 |
| 后台与新线程 | 行尾 `&` 异步执行，`^` 新线程同步执行（与 POSIX 作业控制不同，用前在目标核对） |
| 批处理 `shfile` | 逐行命令执行，默认无条件分支、循环、函数与局部作用域 |
| 注释与续行 | 行首 `#` 注释整行，行尾 `\` 续行（双引号内转义可能产生真实换行） |
| 中断与自查 | 日常交互避免误发 `Ctrl+X`（`0x18`），宿主机串口默认将其作为 `OPT_MON_TRAP` 触发热复位（需主动热复位时改用 `sydb.py serial reset`）。用 `help` 或 `help <cmd>` 核对命令与参数 |
