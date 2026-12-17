# SylixOS 移植与平台差异

按实际依赖选择上游分支（FreeBSD、Linux、POSIX、RTOS 无固定优先级，逐项核对同名接口），将平台差异收敛在最小范围。制品检索与发布见 [armory.md](armory.md)，工程创建与构建见 [realevo-stream.md](realevo-stream.md)，目标操作与调试见 [board.md](board.md) 和 [gdb.md](gdb.md)。

## 移植工作流与构建选型

1. 先查现成制品：移植主程序或补齐第三方依赖前，先用 `armory search` 查运行时包与 `*-devel` 开发包，已有可用包时不重复移植。
2. 优先用 RealEvo-Stream 托管构建：上游使用 CMake、Autotools 或 Meson 时，先用 `rl-project create --source=...` 生成工程与交叉配置，避免手工维护交叉宏和工具链参数。脱离工作区独立交叉编译时，再显式引用 RealEvo 目录下的 `sylixos.toolchain.cmake` 或 `sylixos.toolchain.autotools.sh` 与 `config.site-sylixos`。
3. 隔离上游与移植改动：项目无既有分支约定时，建议将上游仓库设为只读 `upstream`（禁用推送），在独立移植分支（如 `feat/sylixos`）承载最小化改动，便于对照基线升级。
4. 闭环验证：交叉编译通过后，依次执行 `rl-build symbolcheck`、交叉 `readelf -d` 检查动态依赖，再部署到目标板实测。第三方命令行工具在无特殊路径要求时优先放到 `/usr/local/bin`，避免污染 `/bin`。

## 头文件声明与内核实现差异

不要仅凭 SDK 头文件存在声明就假定接口可用。SylixOS 头文件声明了大量 POSIX 接口，其中部分在内核中是返回 `ENOSYS` 的空桩。评估可行性与编写适配层前，核对当前 `libsylixos` 源码、RealEvo 的 `config/automake/config.site-sylixos` 并在目标板实测。

- 进程创建：`fork()` 头文件有声明但内核实现返回 `ENOSYS`，不存在复制当前地址空间的路径，进程创建须改用 `posix_spawn` 或 `exec`。
- 其他常见缺失或桩接口：`vfork`、`epoll_create*`、`openat` 等 `*at` 文件接口、`sendfile`、`link` 等常不可用，具体支持范围以当前 SDK 与目标版本为准。

## 平台 API 差异核对点

| 差异点 | 核对内容 | 适配边界 |
| --- | --- | --- |
| `cpuset`、线程命名、CPU 数量 | 类型布局、函数原型、名称长度限制、在线 CPU 查询 | 勿按名直接 `typedef` 或假定原型相同 |
| `thr_self` 与 `pthread_self` | 调用方需要内核线程 ID 还是 `pthread` 句柄 | 不可仅凭“线程 ID”字样互换 |
| `MADV_NOCORE` 与 `MADV_DONTDUMP` | SDK 定义、运行支持及安全与功能要求 | 勿设为 `0` 掩盖缺失，仅按允许降级方案处理 |
| `optarg` 与 `optind` | 头文件实现为宏、TLS 还是外部变量 | 采用实际声明，勿复制他处 `extern` |
| `SCHED_OTHER` 与 `SCHED_RR` | 当前常量定义与实际调度语义 | 数值相等时处理 `switch` 重复 `case`，勿据此假定策略等价 |

## 通用内核与 POSIX 历史坑

以下为历史项目实测线索，非通用默认值。套用前须在当前 SDK 与目标核实复现。

### 文件映射写后陈旧（`MAP_SHARED` 加 `pwrite`）

- 建立只读 `MAP_SHARED` 映射并读入页后，用 `pwrite` 修改同一页，普通读返回新内容而原映射仍返回旧页（新建映射可见新内容），导致依赖映射读元数据的数据库报页状态异常。
- 绕过方向为改用按需 `pread` 加写后失效页缓存，或堆缓冲加写后 `msync(MS_INVALIDATE)`。

### 匿名私有映射物理页回收

- 对匿名私有堆区间按原权限重新 `mmap` 可能不触发物理页回收，导致释放统计增加但物理内存仍驻留。
- 区间归属本进程且内容可丢弃时，连续两次固定地址 `mmap` 可排查为绕过方案。先设 `PROT_NONE` 触发物理页失效与回收，再恢复 `PROT_READ | PROT_WRITE` 保留虚拟地址区间（下次访问缺页装入零页）。套用前须在当前内核验证物理回收与清零保证。

### 内核 `errno` 污染与非阻塞连接

- 历史 `poll` 或 `ppoll` 经 `pselect` 唤醒套接字时，信号量释放路径可能写入线程 `errno`，连接失败路径再将其保存到套接字错误状态（`SO_ERROR`）。
- 历史内核错误码线索（数值以当前 SDK 为准，代码中用符号常量勿硬编码）：`ERROR_EVENT_FULL = 1503`（事件状态而非连接拒绝）、`ERROR_THREAD_WAIT_TIMEOUT = 506`、`ERROR_EVENT_NULL = 1502`。
- 诊断时记录每次 `connect`、`poll`/`ppoll`、`getsockopt(SO_ERROR)` 返回值及调用后立即保存的 `errno`、`SO_ERROR` 与就绪事件。仅在复现证据能区分真实网络失败与污染时于套接字路径做最小兼容，保留原始错误。禁止修改通用 `strerror`、`warn`、`err` 或全局 `errno` 转换。
- 遇就绪但 `SO_ERROR == EINPROGRESS` 时，不要直接判定连接成功。若用 `getpeername` 辅助确认，须实测覆盖成功、拒绝、重置、超时与取消路径，确保失败不被误判。

### `SOCK_NONBLOCK`、`accept4` 与事件后端

- 历史记录中 `SOCK_NONBLOCK` 与 `accept4` 可能只改 lwIP 状态而未同步 VFS `O_NONBLOCK`。核对 `fcntl` 状态与实际阻塞行为，确认失效时再显式设 `O_NONBLOCK` 或 `FD_CLOEXEC`，勿无条件改写所有描述符。
- 检查事件后端 `POLLIN`、`POLLOUT`、超时、唤醒及 `poll` 是否经 `pselect` 实现，勿伪造就绪或缩短轮询间隔。
