# 板卡操作、文件传输与目标 Shell

## 目标与凭据

- 目标 IP、端口与测试约定取自当前项目或用户，项目有测试指南时先读。缺失主机或超时时只排查当前目标，绝不扫网或因失败换板。
- 默认凭据为 `root` / `root`，仅在用户声明已改凭据或认证失败时询问。密码不写入命令行、日志或报告。

## 首选路径：`sydb.py`（arm64 与 x86-64）

arm64 与 x86-64 默认优先使用 `<SKILL_DIR>/scripts/sydb.py`（仅依赖 Python 3 标准库），首次连接自动识别架构并推送 `bin/boardd-{arm64,x86_64}` 至 `/tmp/.sydb/boardd`。完整子命令与避坑规则见 [sydb.md](sydb.md)。

- 环境变量覆盖：`SYDB_BOARD`、`SYDB_PORT`（默认 `23987`）、`SYDB_TIMEOUT`（默认 `30` 秒）、`SYDB_ARCH`、`SYDB_BOARDD_BIN`、`SYDB_KPROBE_KO`、`SYDB_GDB`、`SYDB_SYSROOT`。
- 常用示例：

```bash
python3 <SKILL_DIR>/scripts/sydb.py daemon start
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> ping
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> ps --grep node
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> mem
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> put --verify local.bin /tmp/remote.bin
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> sync ./dist /tmp/dist --delete
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> exec --cwd /tmp --stack-size 2M -- /tmp/app --version
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> shell "ts" --head 20
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> kill <PID> --signal USR1 --match app
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> snapshot --out ./snap --pid <PID> --log /tmp/app.log
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> kprobe load && python3 <SKILL_DIR>/scripts/sydb.py --board <IP> kprobe diff --interval 3.0
python3 <SKILL_DIR>/scripts/sydb.py serial send <SERIAL_HOST:PORT> "ps"
python3 <SKILL_DIR>/scripts/sydb.py serial reset <SERIAL_HOST:PORT>
python3 <SKILL_DIR>/scripts/sydb.py --board <IP> shutdown
```

## 板端通用边界

- **默认端口冲突**：`23987` 被占用时直接传 `--port <空闲端口>`。
- **SylixOS 信号编号差异**：`SIGUSR1=30`、`SIGUSR2=31`（`10=SIGBUS`、`12=SIGUNUSED2`），勿按 Linux 编号传 `10`/`12`。
- **内建命令非独立 ELF**：`sh`/`echo`/`true`/`false`/`sleep` 在 SylixOS 为 `ttinyShell` 内建命令，`exec` 或 `posix_spawn` 勿直接调用；先确认 `/usr/bin`、`/bin`、`/usr/local/bin` 实有二进制。
- **手动清理 `/tmp`（ramfs）ELF**：先用 `ps`/`lsof` 确认无存活进程映射；若仍被映射则保留原文件或重启清零，避免 ramfs 复用 `st_ino` 命中 `LW_LD_VMSAFE_SHARE` 导致新上传 ELF 错映射旧代码页。

## 备用路径：`telnet_runner.py` 与 `ftp_client.py`

非 arm64/x86-64 架构、`/tmp` 不可写、`boardd` 无法拉起、重启后需要 `--wait-ready` 或需极简原始 Telnet 交互时回退。完整参数见各脚本 `--help`。

- **选项位置陷阱**：`ftp_client.py` 全局选项（如 `--port`、`--timeout`、`-u`）必须放在 `<IP>` 之前；`telnet_runner.py` 兼容放在 `<IP>` 之后，但位置命令后勿再跟脚本选项（否则并入远端命令）。
- **`telnet_runner.py` 边界**：
  - 连续命令优先用多个 `-c` 合并到单会话（默认不输出分段头，需区分传 `--headers`）。
  - 默认 `--shell ttinyshell` 拦截控制字符与 `&&`/`||`/`;`/单引号/`2>&1`，但放行 `@sylixos/binutils` 的 `pipe ... | ...`（普通命令禁裸 `|`）；仅确认目标语法或需行尾 `&`/`^` 时传 `--raw`（更推荐上传 `shfile`）。
  - 退出码：`0` 仅表示识别到提示符（不代表语义成功）；`1` 参数/校验/断连/接收错误；`2` 超时（不停止远端进程）；`3` 检测到常见 Shell 报错（`--continue-on-error` 继续后续 `-c` 仍返 `3`，`--no-fail-on-shell-error` 返 `0`）。
- **`ftp_client.py` 边界**：读、写与建目录遇暂时性网络错误或 `4xx` 最多重试 3 次；`delete`/`rmdir`/`rmtree` 仅执行 1 次，中断后先查残留。SylixOS FTP 中 `DELE` 返回 `257`（非标准 `250`），`NLST` 返回 `550` 可能是空目录（自写 `ftplib` 勿直接调用 `delete()`/`rmd()`）。

```bash
python3 <SKILL_DIR>/scripts/ftp_client.py <IP> upload --mkdir --replace --verify build/app /apps/app
python3 <SKILL_DIR>/scripts/telnet_runner.py <IP> -c "chmod 755 /apps/app" -c "/apps/app --version"
python3 <SKILL_DIR>/scripts/telnet_runner.py <IP> -c "cat /apps/app.log" --grep "err|warn" -i --tail 50
python3 <SKILL_DIR>/scripts/telnet_runner.py --wait-ready 60 <IP> "cat /proc/version"
```

- 多行脚本与数据文件在本机生成后 FTP 上传，再单行绝对路径执行；勿用 here-doc 或 `node -e` 写多行内容。
- 断线后仍需完整输出时，按目标后台机制运行并在末尾加 `8>/绝对路径/out.txt`（上传 `shfile` 或核实后传 `--raw`），事后 FTP 下载。
- 缺常用命令行工具时可通过 Armory 安装 `@sylixos/binutils`（见 [armory.md](armory.md)）。缺库报错先查路径、依赖、符号与版本，勿盲目重传。

## ttinyShell 语法速查

| 语法点 | ttinyShell 规则与边界 |
| --- | --- |
| 引号与禁用写法 | 含空格参数用双引号 `"..."`。勿默认用单引号 `'`、`&&`、`||`、`;`、`$(...)`、反引号、通配符或 `sh -c`；普通命令勿用 `|`（装 `@sylixos/binutils` 后可用 `pipe ... \| ...`） |
| 变量与环境 | 支持 `${VAR}` 与 `NAME=val`（区分系统与进程环境），不支持 `$?`、`$!`、位置参数与算术展开 |
| 重定向 | 支持 `>`、`1>`、`2>`、`8>`（合并 stdout/stderr，3.6.5/3.9.0 可用，`2>&1` 报错）、`>>`、`0<`。须置于行尾且无空格，多重重定向可能仅最后一项生效 |
| 后台与新线程 | 行尾 `&` 异步执行，`^` 新线程同步执行（与 POSIX 作业控制不同，用前核对） |
| 批处理 `shfile` | 逐行执行，默认无条件分支、循环、函数与局部作用域 |
| 注释与续行 | 行首 `#` 注释整行，行尾 `\` 续行（双引号内转义可能产生真实换行） |
| 中断与自查 | 日常交互避免误发 `Ctrl+X`（`0x18`），串口默认作 `OPT_MON_TRAP` 触发热复位（主动复位用 `sydb.py serial reset`）；命令语义以 `help <cmd>` 为准 |
