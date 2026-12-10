# SylixOS 移植与平台差异

按实际依赖选择上游分支（FreeBSD / Linux / POSIX / RTOS 无固定优先级，逐项核对同名接口），将平台差异收敛在最小范围。相关参考：[board.md](board.md)、[gdb.md](gdb.md)、[armory.md](armory.md)（移植版本命名）、[runtime-cases.md](runtime-cases.md)（Node / V8 / libuv / Go 运行时线索）。

## 平台 API 差异核对点

| 差异点 | 核对内容 | 适配边界 |
| --- | --- | --- |
| `epoll`/`kqueue` vs `poll`/`select` | SDK 可用接口、触发模式、事件掩码、fd 范围、超时与关闭竞态 | 更换后端须验语义；shim 属新增依赖，勿默认引入 |
| `cpuset`、线程命名、CPU 数量 | 类型布局、函数原型、名称长度限制、在线 CPU 查询 | 勿按名直接 `typedef` 或假定原型相同 |
| `thr_self` vs `pthread_self` | 调用方需要内核线程 ID 还是 `pthread` 句柄 | 不可仅凭“线程 ID”字样互换 |
| `flock` vs `fcntl` 锁 | 所有权、范围、继承、关闭 fd、跨进程与阻塞语义 | 不做通用等价 shim；无等价实现时明示限制 |
| 匿名 `mmap`、连续内存与 DMA | 虚拟/物理连续性、对齐、缓存一致性、权限与设备约束 | 匿名映射不可充当 DMA 物理连续内存 |
| `MADV_NOCORE`/`MADV_DONTDUMP` | SDK 定义、运行支持及安全/功能要求 | 勿设为 `0` 掩盖缺失；仅按允许降级方案处理 |
| `optarg`/`optind` 等 | 头文件实现为宏、TLS 还是外部变量 | 采用实际声明，勿复制他处 `extern` |
| `SCHED_OTHER`/`SCHED_RR` | 当前常量定义与实际调度语义 | 数值相等时处理 `switch` 重复 `case`，勿据此假定策略等价 |
| `sysctl`、huge pages、`pagemap`、UIO/VFIO、MMIO | 当前系统提供能力与调用方需求 | 缺失时查受支持替代方案；普通内存或编译常量不等价 |

## 通用内核与 POSIX 历史坑

以下为历史项目实测线索，**非通用默认值**，套用前须在当前 SDK 与目标核实复现：

### 文件映射写后陈旧（`MAP_SHARED` + `pwrite`）
- **现象**：建立只读 `MAP_SHARED` 映射并读入页后，用 `pwrite` 修改同一页，普通读返回新内容而原映射仍返回旧页（新建映射可见新内容），导致依赖映射读元数据的数据库报页状态异常。
- **绕过线索**：改用按需 `pread` + 写后失效页缓存，或堆缓冲 + 写后 `msync(MS_INVALIDATE)`。

### 内核 `errno` 污染与非阻塞连接（sbase / cmd_relic 线索）
- **现象与路径**：历史 `poll`/`ppoll` 经 `pselect` 唤醒套接字时，信号量释放路径可能写入线程 `errno`，连接失败路径又将其保存到套接字错误状态（`SO_ERROR`）。
- **历史内核错误码线索**（数值以当前 SDK 为准，代码中用符号常量勿硬编码）：`ERROR_EVENT_FULL = 1503`（事件状态而非连接拒绝）、`ERROR_THREAD_WAIT_TIMEOUT = 506`、`ERROR_EVENT_NULL = 1502`。
- **诊断与边界**：记录每次 `connect`、`poll`/`ppoll`、`getsockopt(SO_ERROR)` 返回值及调用后立即保存的 `errno`、`SO_ERROR` 与就绪事件。仅在复现证据能区分真实网络失败与污染时于套接字路径做最小兼容，保留原始错误；**禁止修改通用 `strerror`/`warn`/`err` 或全局 `errno` 转换**。

### `SOCK_NONBLOCK` / `accept4` 与事件后端
- 历史记录中 `SOCK_NONBLOCK` / `accept4` 可能只改 lwIP 状态而未同步 VFS `O_NONBLOCK`。核对 `fcntl` 状态与实际阻塞行为，确认失效时再显式设 `O_NONBLOCK` / `FD_CLOEXEC`，勿无条件改写所有描述符。
- 检查事件后端 `POLLIN`/`POLLOUT`、超时、唤醒与 `poll` 是否经 `pselect` 实现，勿伪造就绪或缩短轮询间隔。
