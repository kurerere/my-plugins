# SylixOS 移植与平台差异

按实际依赖选择上游分支（FreeBSD、Linux、POSIX、RTOS 无固定优先级，逐项核对同名接口），将平台差异收敛在最小范围。新建工程、交叉编译、产物部署、离线 ELF/ABI 校验与打包首选独立的 `sycc` 技能，制品检索与远端安装见 [armory.md](armory.md)，旧 `.rlproject` 工程兼容见 [realevo-stream.md](realevo-stream.md)，目标运行与调试见 [board.md](board.md) 和 [gdb.md](gdb.md)。

## 移植工作流与构建选型

1. 先查现成制品：移植主程序或补齐第三方依赖前，先用 `armory search` 查运行时包与 `*-devel` 开发包，已有可用包时不重复移植。`-devel` 依赖优先用 `sycc dep fetch` 拉取至只读缓存目录，不污染共享 rootfs。
2. 优先用 `sycc` 托管交叉构建：新建空白工程用 `sycc create`；已有上游目录（CMake、Autotools、Make、GYP 或自定义脚本）先用 `sycc init` 生成 `.sycc/` 配置并通过 `sycc build --platform ...` / `sycc cmake` / `sycc run` 构建（详见独立的 `sycc` 技能），零 `.realevo/` 耦合且自动管理多架构 ABI 与只读 Base 视图。既有 `.rlproject` 工程可用 `sycc migrate` 迁移；仅明确要求维持旧工作区时回退 `rl-project` / `rl-build`（见 [realevo-stream.md](realevo-stream.md)）。
3. 隔离上游与移植改动：项目无既有分支约定时，建议将上游仓库设为只读 `upstream`（禁用推送），在独立移植分支（如 `feat/sylixos`）承载最小化改动，便于对照基线升级。
4. 闭环验证：交叉编译通过后用 `sycc verify <elf...> --platform <plat>` 做离线校验（旧工程回退 `rl-build symbolcheck` 与手工 `readelf`/`nm`），再用 `sycc deploy --device <alias|ip>` 部署实测。第三方 CLI 工具无特殊路径要求时优先放到 `/usr/local/bin`，避免污染 `/bin`。

## 头文件声明与内核实现差异

不要仅凭 SDK 头文件存在声明就假定接口可用。SylixOS 头文件声明了大量 POSIX 接口，其中部分在内核中是返回 `ENOSYS` 的空桩。评估可行性与编写适配层前，核对当前 `libsylixos` 源码、RealEvo 的 `config/automake/config.site-sylixos` 并在目标板实测。

- 进程创建：`fork()` 头文件有声明但内核实现返回 `ENOSYS`，不存在复制当前地址空间的路径，进程创建须改用 `posix_spawn` 或 `exec`。
- 可选内核模块符号。SylixOS 应用以 `-shared` 链接，链接期不拦截未定义符号。例如 SysV SHM 接口 `shmget`、`shmat`、`shmdt` 和 `shmctl` 位于可选模块 `xsiipc.ko`，不在基线 `symbol.c` 导出表中。目标板未加载对应模块时运行期会报 `[ld] can not find symbol`。应比对 `nm -D --undefined-only` 的全部 `U` 符号与当前 SDK `symbol.c`、`libvpmpdm.so`、`libcextern.so` 导出表，优先通过上游开关（如 `CONFIG_NO_SHM`）裁剪可选特性。
- 其他常见缺失或桩接口：`vfork`、`openat` 等 `*at` 文件接口、`sendfile`、`link`、`getauxval` 等常不可用，具体支持范围以当前 SDK 与目标版本为准。`epoll` 在 3.6.5/3.9.x 中均默认导出（`LW_CFG_EPOLL_EN=1`），但 `epoll` 与 `poll`/`ppoll` 底层均由 `pselect`（`FD_SETSIZE=2048`）模拟，`epoll` 不支持 `EPOLLET`/`EPOLLRDHUP` 且性能低于 `select`/`poll`，`poll` 异常集仅置 `POLLERR`（无 `POLLHUP`/`POLLRDHUP`）。其中 `getauxval` 在用户态与内核符号表均未导出，`-shared` 链接期不拦截，板端加载报 `[ld] can not find symbol: getauxval`；AArch64 如需探测硬件能力仅可弱引用 `bspInfoHwcap()`（现有 BSP 未置位 `HWCAP_ATOMICS`）。
- 原生 ELF TLS：SylixOS 加载器未实现标准原生 ELF TLS 重定位（如 `R_AARCH64_TLS*`、`R_X86_64_TPOFF*`）与 `.tdata`/DTV 初始化，仅面向 Go runtime 提供 16B 纯零静态 `PT_TLS` 槽位（`.init_array` 期间 `TPIDR_EL0` 仍为 `0`）。C/C++ 移植与工具链配置须维持 emulated TLS（GCC `--disable-tls` / Clang `-femulated-tls`），具体以当前内核 `elf_loader.c` 与架构 `*Elf.c` 为准。
- `STT_GNU_IFUNC` / `R_*_IRELATIVE`：加载器不支持 IFUNC 间接重定位。移植含多版本分发的库（如 `libatomic`、`target_clones` 或 configure `try_ifunc`）时须显式关闭，避免宿主机编过而板端加载报 `ERROR_LOADER_RELOCATE`。
- 非 C / FFI 绑定（Rust/Go/Zig 等）不可照搬 POSIX 原型或 Linux 结构体布局：须对照目标 Base 头文件核对类型宽度、符号性与结构体字段（例如 `struct dirent` 无 `d_ino`/`d_reclen`、`sockaddr*` 带 BSD 首字节 `*_len`、`nl_item` 为 `long`、`kill`/`sigqueue` 首参为 `ULONG`、`fgets` 长度参数为 `size_t`），并比对基线动态符号表（`*at` 族仅新版 ECS 提供、旧基线缺失）。

## 平台 API 差异核对点

| 差异点 | 核对内容 | 适配边界 |
| --- | --- | --- |
| `cpuset`、线程命名、CPU 数量 | `sched_setaffinity` 调用 `vprocSetAffinity()` 改写整进程亲和度。未绑核线程调用 `_ThreadGetAffinity()` 返回全 0 的 `cpu_set_t`（含义为任意核可调度）。 | 当前线程绑核改用 `pthread_setaffinity_np(pthread_self(), ...)`。读取 `cpu_set_t` 后若全 0 且后续逻辑遍历置位核，将其展开为 `0` 到 `sysconf(_SC_NPROCESSORS_CONF) - 1`。 |
| `thr_self` 与 `pthread_self` | 调用方需要内核线程 ID 还是 `pthread` 句柄 | 不可仅凭“线程 ID”字样互换 |
| `MADV_NOCORE` 与 `MADV_DONTDUMP` | SDK 定义、运行支持及安全与功能要求 | 勿设为 `0` 掩盖缺失，仅按允许降级方案处理 |
| `optarg` 与 `optind` | 头文件实现为宏、TLS 还是外部变量 | 采用实际声明，勿复制他处 `extern` |
| `SCHED_OTHER` 与 `SCHED_RR` | 当前常量定义与实际调度语义 | 数值相等时处理 `switch` 重复 `case`，勿据此假定策略等价 |
| `EOVERFLOW` 与 `E2BIG` | 头文件常量数值定义 | 数值相等时保护 `errno` `switch` 重复 `case` |
| 64 位堆分配对齐（`ptmalloc3`） | 64 位 `malloc()` 仅保证 `MALLOC_ALIGNMENT = 8`（区别于 Linux 64 位的 16 字节对齐） | 要求 `>= 16B` 对齐（`u128`/SIMD/16B 原子操作等）须走 `posix_memalign` 或在运行时将自然对齐下限设为 8 |
| `_SC_ARG_MAX` 与 `posix_spawn` 参数上限 | `sysconf(_SC_ARG_MAX)` 返回 `LW_CFG_SHELL_MAX_KEYWORDLEN`（远小于 POSIX 最小值），ARM64 `PAGE_SIZE` 可为 64 KiB；`posix_spawn` 超出 `LW_CFG_SHELL_MAX_PARAMNUM` 项 `argv`/`envp` 时静默截断不报 `E2BIG` | 批处理工具勿按 `ARG_MAX - PAGE_SIZE` 扣减预算；调用侧须限制单次参数个数并自动拆批 |
| 系统根证书路径 | 目标板通常无 `/etc/ssl`、`/etc/pki`、`/usr/share/ca-certificates`，且 `SSL_CERT_FILE`/`SSL_CERT_DIR` 可能未设或仅设含 bundle 文件的目录 | TLS/证书探测层将 `/lib/jsre/certs/ca-certificates.crt`（及目录 `/lib/jsre/certs`）纳入默认候选并保留环境变量覆盖 |
| `sys/wait.h` 状态宏非互斥 | `WIFEXITED`（`(s & 0xff00) == 0`）、`WIFSIGNALED`（`(s & 0xff00) != 0`）与 `WIFSTOPPED`（`(s & 0xff0000) != 0`）重叠；子进程暂停（如 `0x110000`）时 `WIFSTOPPED` 与 `WIFEXITED` 同时为真 | 非 C 绑定或包装层判断 `WIFEXITED`/`WIFSIGNALED` 前须先排除 `WIFSTOPPED(s)` |
| `realpath()` 与 `dl_iterate_phdr` | 3.6.5/3.9.0 的 `sys_realpath()` 仅调 `ioFullFileNameGet` 归一 `.`/`..`，不展开路径内符号链接；双基线均未导出 `dl_iterate_phdr` | 需要真实物理路径须逐级 `readlink` 展开；DWARF 栈回溯符号化（如 `gimli`/libbacktrace）须降级 `dladdr` |

## 跨架构扩展（含 x86-64）

已有 ARM64 移植项目扩展到 x86-64 或其他架构时，按以下顺序核对并验证。

1. 核对多架构构建与打包配置。检查 `.sycc/config.toml` 的 `[targets]` 与 `[[armory]]` 配置（旧工程核对 `.rlproject/.rlconfig` 的 `platform` 字段、`Makefile` 工具链 `PATH` 追加逻辑、`armory.json` 或 `.armoryrc.json` 以及打包脚本），去掉 `ARM64_GENERIC` 或 `platforms[0]` 硬编码。
2. 核对静态 ELF、基线符号与 ABI。优先运行 `sycc verify <elf> --base <base> --arch X86_64`；手工或脚本复核时用 `readelf -h` 确认 `ELF64` 与 `Advanced Micro Devices X86-64`，导出基线动态符号须用 `readelf -W --dyn-syms`（勿加 `-s`，GNU `readelf -Ws --dyn-syms` 会混入 `.symtab` 与 `HIDDEN` 符号）；校验 `.so`（禁链 `libvpmpdm.so`）时须从允许集剔除 `libvpmpdm.so` 独占符号（仅放行宿主进程单实例全局符号 `environ` 与 `__gnu_unwind_{object_mutex,seen_objects,unseen_objects}`）。
3. 排查新激活的架构分支与线程生命周期。检索上游 `__x86_64__`、`cpuid`、`rdtsc`、SSE 和 `long double` 分支，核对其兼容 `-m64 -mno-red-zone -mlong-double-64`（由 `sycc` 或旧 `sylixos.toolchain.cmake` 注入）。同步复核线程 CPU 亲和度与后台线程退出回收逻辑。
4. 在目标板隔离目录实测。先只读执行 `uname -a`、`modules`、`cat /etc/profile`、`df` 与 `ll /` 确认内核、已加载 `.ko`、`VPROC_EXIT_FORCE` 和可写挂载点。再上传二进制到独立临时目录测试常规路径、x86-64 专属路径和异常退出码，测完删除临时目录。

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

- 3.9.1 LTS 与 3.9.0 ECS 双板实测：`socket`/`socketpair`/`pipe2`/`eventfd` 原生支持 `*_NONBLOCK`/`*_CLOEXEC`，且 `accept`/`accept4` 不继承监听 socket 的 `O_NONBLOCK`（旧版本或特定协议族仍以实测为准）。跨版本差异：`pipe2` 非阻塞空读在 3.9.1 LTS 返 `-1/EAGAIN`、在 3.9.0 ECS 返 `0`；`eventfd` 非阻塞空读双基线均置 `EAGAIN` 但返 `0`。
- 检查事件后端 `POLLIN`、`POLLOUT`、超时、唤醒及 `poll` 是否经 `pselect` 实现，勿伪造就绪或缩短轮询间隔。

### `VPROC_EXIT_FORCE` 与非主线程 `exit()` 导致 `SIGKILL`/`SIGTERM` 退出状态字污染

- 目标板 `/etc/profile` 开启 `VPROC_EXIT_FORCE="1"` 时，主线程从 `main()` 返回会进入 `vprocExit()`。该流程早于 `vprocAtExit()` 执行 `vprocThreadKill()`，向残留子线程发送 `SIGKILL`。子线程在 `__signalKillHandle()` 中调用 `vprocSetImmediatelyTerm(pid, SIGKILL)` 写入 `VP_iExitSignal = 9`，导致父进程 `waitpid()` 收到 `status = 2304`（`0x0900`），覆盖正常的 `exit(0)`。
- 即使在 `VPROC_EXIT_FORCE="0"` 下，**非主线程调用 `exit(code)` / `_exit(code)`** 也会经 `sigqueue(SIGTERM, code)` 通知主线程，使 `waitpid()` 收到 `0x0f00 | (code & 0xFF)`（外部真实 `kill -TERM` 固定为 `0x0f01`）；若进程自定义了 `SIGTERM` 处理器或设为 `SIG_IGN`，非主线程 `exit()` 会被拦截导致主线程无法退出。
- 凡是自建后台线程池或应用内 AIO 工作线程的程序，必须在 `main()` 返回前主动唤醒并通过 `API_ThreadJoin` 或 `pthread_join` 回收全部后台线程，不能放到 `atexit()` 或析构函数中。
- 验证子进程真实退出状态时，使用 `posix_spawn` 配合 `waitpid` 校验 `WIFEXITED(status)` 和 `WEXITSTATUS(status)`，不以 ttinyShell 的 `echo $?` 作为唯一依据。

### 动态 `libstdc++.so` 隐藏 unwinder 导致 C++ 异常 `terminate`

- 部分 Base 的 `libstdc++.so` 将 `_Unwind_RaiseException`、`__register_frame_info` 设为 `LOCAL` 隐藏符号。应用同时动态链接 `libstdc++.so` 与静态 `libgcc.a` 时，两套 FDE 表相互分离，抛异常会因查不到应用 FDE 直接触发 `terminate`（RC=134）。
- 排查时用 `readelf -sW libstdc++.so` 核查 `_Unwind_RaiseException` 绑定属性（`LOCAL` 即受影响）；规避方案为统一改用 `-static-libstdc++` 并补齐 `-ldsohandle -lcextern`。
