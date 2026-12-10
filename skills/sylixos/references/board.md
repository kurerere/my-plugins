# 板卡操作、文件传输与目标 Shell

## 目标与凭据

- 目标 IP、端口与测试约定取自当前项目或用户（有目标测试指南时先读）。缺失主机或超时时只排查当前目标，**绝不扫描网络或因失败换板**。
- 默认凭据 `root` / `root`；通过 `-u/--user` 或环境变量 `SYLIXOS_USER`、`SYLIXOS_PASSWORD` 覆盖（密码不写入命令行、日志或报告）。仅在用户声明已改凭据或明确认证失败时询问。

## 随包脚本关键约束（完整参数见 `--help`）

除 `telnet_runner.py` 的 `-c/--cmd` 兼容放在 `<IP>` 后外，两个脚本的**其余全局选项（如 `--port`/`--timeout`/`--wait-ready`/`-u`）都必须放在 `<IP>` 之前**。

### `telnet_runner.py`
- 每次调用新建会话；`-c/--cmd` 可重复用于同一会话顺序执行多条命令，`--wait-ready <SEC>` 用于重启后轮询就绪，`--log-only --output <FILE>` 静默落盘。
- 默认 `--shell ttinyshell`，连接前在本地拦截空命令、控制字符及未加双引号的特殊语法（`&&`、`||`、`;`、`|`、`&`、`^`、`<<`、`$(`、反引号、未引用 `'`、末尾 `\`）；仅当目标确认运行 POSIX Shell，或已核实 ttinyShell 语法且确需直接传行尾 `&`/`^` 时传 `--raw`（更推荐上传 `shfile` 执行）。
- **退出码语义**：
  - `0`：识别到提示符（**不代表远端命令语义成功**）；
  - `1`：参数、本地校验、连接关闭或接收错误；
  - `2`：超时（**不会停止远端进程**，结果未知，先只读排查）；
  - `3`：检测到常见 Shell 报错（需忽略非致命报错时传 `--no-fail-on-shell-error`）。

### `ftp_client.py`
- 支持 `upload`（`--mkdir`/`--replace`/`--verify`/`--progress`）、`download`、`list`、`size`、`mkdir`、`delete`、`rmdir`、`rmtree`（`--dry-run`/`--contents-only`）。
- 远端路径须为绝对路径；仅 `list` 允许 `/`，其余命令拒绝根目录。
- 读/写/建目录遇暂时性网络错误或 `4xx` 最多重试 3 次；**`delete` / `rmdir` / `rmtree` 仅执行 1 次**，中断后须先查剩余内容。
- **SylixOS FTP 怪癖**：`DELE` 返回 `257` 而非标准 `250`（脚本接受任意 `2xx`，自写 `ftplib` 勿直接调 `delete()`/`rmd()`）；`NLST` 返回 `550` 可能是空目录（脚本通过 `CWD` + `LIST` 判别）。

## 高频部署示例

```bash
python3 <SKILL_DIR>/scripts/ftp_client.py <IP> upload --mkdir --replace --verify build/app /apps/app
python3 <SKILL_DIR>/scripts/telnet_runner.py <IP> -c "chmod 755 /apps/app" -c "/apps/app --version"
python3 <SKILL_DIR>/scripts/telnet_runner.py <IP> -c "sync" -c "reboot"
python3 <SKILL_DIR>/scripts/telnet_runner.py --wait-ready 60 <IP> "cat /proc/version"
```

- 多行脚本与数据文件在本机生成后 FTP 上传，再单行传绝对路径执行；勿用 here-doc 或 `node -e` 写多行内容。
- 断线后仍需保留完整输出时，按目标后台机制运行并在末尾加 `8>/绝对路径/out.txt`（通过上传 `shfile`，或核实语法后传 `--raw`），事后 FTP 下载。
- 加载器报缺库时先查路径、依赖、符号与版本，勿盲目重传；`chmod`/`kill`/`gzip`/`env`/`ll` 语义以目标 `help <cmd>` 为准。

## ttinyShell 语法速查

| 语法点 | ttinyShell 规则与边界 |
| --- | --- |
| 引号与禁止写法 | 含空格参数用双引号 `"..."`；勿默认使用单引号 `'`、`&&`、`||`、`;`、`|`、`$(...)`、反引号、通配符或 `sh -c` |
| 变量与环境 | 支持 `${VAR}` 展开与 `NAME=val`（区分系统与进程环境）；不支持 `$?`、`$!`、位置参数与算术展开 |
| 重定向 | `>file`、`1>file`、`2>file`、`8>file`（合并 stdout/stderr，3.6.5/3.9.0 实测可用；`2>&1` 报 `can not process redirect`）、`>>`、`0<file`；须置于行尾且符号与文件名间无空格，多重重定向可能仅生效最后一项 |
| 后台与新线程 | 行尾 `&` 异步执行，`^` 新线程同步执行（与 POSIX 作业控制不同，用前在目标核对） |
| 批处理 `shfile` | 逐行命令执行，默认无条件分支、循环、函数与局部作用域 |
| 注释与续行 | 行首 `#` 注释整行；行尾 `\` 续行（双引号内转义可能产生真实换行） |
| 中断与自查 | 避免发送 `Ctrl+X`（部分目标视为重置）；用 `help` 或 `help <cmd>` 核对命令与参数 |
