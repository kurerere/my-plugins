# 板卡操作、文件传输与目标 Shell

## 目标与凭据

- 目标 IP、端口与测试约定来自当前项目或用户（有目标测试指南时先读）。缺失主机或连接超时时排查当前目标，**绝不扫描网络或因失败换板**。
- 默认凭据 `root` / `root`；通过 `--user <USER>` 或环境变量 `SYLIXOS_USER`、`SYLIXOS_PASSWORD` 覆盖（密码仅用于认证，不写入命令行、日志或报告）。仅在用户声明已改凭据或明确认证失败时再询问。

## `telnet_runner.py`（命令执行）

每次调用新建 Telnet 会话（全局选项须放在 `<IP>` 之前；默认超时：连接/登录/提示符各 `10s`，命令 `-t/--timeout` `30s`）。

- **Shell 模式**：默认 `--shell ttinyshell`，连接前在本地拦截空命令、控制字符及未加双引号的 POSIX 语法（`&&`、`||`、`;`、`|`、`&`、`^`、`<<`、`$(`、反引号 `` ` ``、未引用 `'`、末尾续行 `\`）。仅当目标已核实运行 POSIX Shell 时使用 `--raw` 或 `--shell raw`。
- **多命令与重启等待**：`-c` / `--cmd <CMD>`（可重复，与位置参数 `command` 互斥）在同一会话内顺序执行多条命令；`--wait-ready <SEC>` 最多等待指定秒数重试连接、登录与初始提示符（默认 `0`，用于重启后恢复轮询）。
- **错误检测与输出**：检测到常见 Shell 报错时返回退出码 `3`（需忽略非致命报错时传 `--no-fail-on-shell-error`）；`--stream` 实时打印刷新；`--output <FILE>` 覆盖写入 UTF-8 文件；`--log-only --output <FILE>` 静默写文件（不输出到 stdout，不可与 `--stream` 合用）。默认超过 1 MiB 转存本机临时文件，自动去除首行回显与末尾提示符并将 CRLF 规范化为 LF。
- **提示符与退出码**：登录后学习提示符，`[用户@主机:路径]#` 格式允许路径变化，其余按登录完整文本匹配（普通输出末尾的 `#`/`=>` 不作结束符）。退出码：`0` 识别到提示符（不代表远端命令语义成功）；`1` 参数/本地校验/连接关闭/接收错误；`2` 超时（不停止远端进程，结果未知，先只读排查）；`3` 检测到 Shell 错误。

## `ftp_client.py`（文件传输与管理）

全局选项放在 `<IP>` 之前（`-p/--port` 默认 `21`，`-t/--timeout` 默认 `10s`，`-u/--user`）。远端路径须为绝对路径并先规范化；仅 `list` 允许 `/`，其余命令拒绝根目录及等价写法。

| 子命令与关键参数 | 行为与约束 |
| --- | --- |
| `upload [--mkdir] [--replace] [--verify] [--progress] <LOCAL> <REMOTE>` | `--mkdir` 自动创建缺失父目录；`--replace` 上传前先删除远端同名文件；`--verify` 同连接回读校验 SHA-256（失败不自动删除远端残留）；`--progress` 每 `0.5s` 向 stderr 报字节/耗时/MiB/s（64 KiB 块） |
| `download [--progress] <LOCAL> <REMOTE>` | 写临时分片再原子替换本地目标；远端不支持 `SIZE` 时仅报已传字节 |
| `list <REMOTE_PATH>` / `size <REMOTE_PATH>` / `mkdir <REMOTE_PATH>` | `mkdir` 自动补建缺失父目录；已知路径优先用 `size` 核对字节数 |
| `delete <REMOTE_FILE>` / `rmdir <REMOTE_DIR>` | 删除单个文件或空目录；非空/目录用 `rmtree` |
| `rmtree [--dry-run] [--contents-only] <REMOTE_DIR>` | 递归删目录树；`--contents-only` 清空目录但保留目录本身；`--dry-run` 仅预览不删 |

- **重试策略**：`upload`、`download`、`list`、`size`、`mkdir` 遇暂时性网络错误/连接中断/FTP `4xx` 最多尝试 3 次（新连接，间隔 `1s`）；`delete`、`rmdir`、`rmtree` 仅执行 1 次（中断后查剩余内容再决定）。认证失败、FTP `5xx`、本地文件错误或校验不一致直接失败。
- **SylixOS FTP 特性**：`DELE` 返回 `257` 而非标准 `250`（脚本接受任意 `2xx`，自写 `ftplib` 勿调 `delete()`/`rmd()`）；`NLST` 返回 `550` 时仅在 `CWD` 成功且 `LIST` 返回零行后按空目录处理。

## 高频部署示例

```bash
python3 <SKILL_DIR>/scripts/ftp_client.py <IP> upload --mkdir --replace --verify build/app /apps/app
python3 <SKILL_DIR>/scripts/telnet_runner.py <IP> -c "chmod 755 /apps/app" -c "/apps/app --version"
python3 <SKILL_DIR>/scripts/telnet_runner.py <IP> -c "sync" -c "reboot"
python3 <SKILL_DIR>/scripts/telnet_runner.py --wait-ready 60 <IP> "cat /proc/version"
```

- 多行脚本与数据文件在本机生成后用 FTP 上传，再单行传绝对路径执行；勿用 here-doc 或 `node -e` 写多行内容。
- 断线后仍需保留完整输出时，按目标后台机制运行并在末尾加 `8>/绝对路径/out.txt`，事后 FTP 下载；加载器报缺库时先查路径、依赖、符号与版本，勿盲目重传；`chmod`/`kill`/`gzip`/`env`/`ll` 语义以目标 `help <cmd>` 为准。

## ttinyShell 语法速查

| 语法点 | ttinyShell 规则与边界 |
| --- | --- |
| 引号与禁止写法 | 含空格参数用双引号 `"..."`；勿默认使用单引号 `'`、`&&`、`||`、`;`、`|`、`$(...)`、反引号、通配符或 `sh -c` |
| 变量与环境 | 支持 `${VAR}` 展开与 `NAME=val`（区分系统与进程环境）；不支持 `$?`、`$!`、位置参数与算术展开 |
| 重定向 | `>file`、`1>file`、`2>file`、`8>file`（合并 stdout/stderr，`8>` 在 3.6.5/3.9.0 实测可用；`2>&1` 报 `can not process redirect`）、`>>`、`0<file`；须置于行尾且符号与文件名间无空格，多重重定向可能仅生效最后一项 |
| 后台与新线程 | 行尾 `&` 异步执行，`^` 新线程同步执行（与 POSIX 作业控制不同；使用前先在目标核对） |
| 批处理 `shfile` | 逐行命令执行，默认无条件分支、循环、函数与局部作用域 |
| 注释与续行 | 行首 `#` 注释整行；行尾 `\` 续行（双引号内转义可能产生真实换行） |
| 中断与自查 | 避免发送 `Ctrl+X`（部分目标视为重置）；用 `help` 或 `help <cmd>` 核对命令与参数 |
