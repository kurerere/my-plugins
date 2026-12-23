# sycc 底层机制与 SylixOS ABI 避坑点

## 工具链物理路径与许可证机制

1. **ACOINFO GCC `cc1` 物理实路径 `/compiler/` 强校验**：
   - ACOINFO 交叉编译器的 `cc1` 启动时会解析 `/proc/<pid>/exe` 的物理路径，要求路径中包含 `/compiler/` 目录段（仅靠软链指向外部目录无法绕过，会直接报 `license invalid`）。
   - 交叉工具链必须物理安放在 `<root>/compiler/<toolchain-dir>`（如 `/opt/acoinfo/realevo-stream/compiler/aarch64-sylixos-toolchain`）。`sycc doctor` 自动校验全部已发现工具链 `cc1` 的 `canonicalize` 路径，并对一等架构执行零落盘编译探针（`-x c -c - -o /dev/null`）。
2. **`lcsproxy` SysV SHM `0x348651fe` 与 `senseshield`**：
   - `cc1` 通过 SysV 共享内存键 `0x348651fe`（可从 `/proc/sysvipc/shm` 核查）向 `lcsproxy` 验证授权；若该 SHM 段缺失，所有交叉编译均会失败，需先排查 `systemctl status lcsproxy`。
   - 当 `/etc/lcsproxy/lcsproxy.conf` 中配置 `lcs_type = server` 时，授权经远端许可服务器获取，不依赖本地加密狗守护进程 `senseshield` / `virboxlcc`（`/tmp/senselinux_pipe`）；此模式下可安全卸载 `senseshield`，但**绝不可停止 `lcsproxy`**。

## 底层解耦机制

1. **双层 Base 元数据与存量 Base 只读探针缓存**：
   - **Base 根索引** `<base>/.sycc-base.json`：记录 `base_flavor`、`kernel_version`、`ecs_version`、`layout`、源码元信息、各组件来源（`source-built`/`prebuilt-only`/`skipped`）与全部平台槽位列表。
   - **槽位 ABI 契约** `<base>/libsylixos/<OUTDIR>/.sycc-abi.json`：记录 `platform`/`arch`/`profile`/`multi_platform`、`toolchain`（`prefix`/`cpu_type`/`fpu_type`/`float_abi`/`max_page_size`）、`kernel_defines`（`LW_CFG_SMP_EN`/`LW_CFG_ARM64_PAGE_SHIFT`/`LW_CFG_CONTAINER_EN`/`LW_CFG_OVERLAYFS_EN` 等）、`capabilities`（`has_libsylixos_a`/`has_symbol_trio`/`has_vmm_flag_user_rdwr`/`has_xcontainer_ko`/`has_libstdcxx_emutls`/`libfastlock_kind`）、核心产物 SHA256、`abi_hash` 与部署清单路径/SHA256。
   - **存量 Base 只读探针缓存**：对无 `.sycc-abi.json` 的旧 Base，只读解析 `config.mk`/`platforms.mk`（兼容 UTF-8/GB18030）、检查 `libsylixos.a` 中 `arm64Mmu{4K,16K,64K}.o` 有效 `.text` 判定 ARM64 页大小、扫描 `symbol.c`/配置头文件与 `libstdc++.so` 推演契约，缓存至 `$XDG_CACHE_HOME/sycc/inferred-abi/<base-hash>/<plat>-<profile>/.sycc-abi.json`（默认 `~/.cache/sycc/inferred-abi/`），绝不写脏源 Base。
   - **统一符号索引**：自动识别嵌套布局（`libsylixos/SylixOS` + `libcextern`）与扁平裸仓、单/多平台目录；一次性合成内核符号集 `K = symbol.c(去宏) ∪ symBsp ∪ symLibc ∪ symSmp(按 SMP/UP) ∪ --allow-ko`（默认不含 `xsiipc.ko`），产出 `app_symbols.rsp`、`so_symbols.rsp` 与 `verify-index.json`。
2. **`Base (RO) -> klib (RO) -> BSP` 单向只读链与 `abi_hash` 强匹配**：
   - 下游禁止触发上游 Base 构建或清理，全部 ABI 参数（`TOOLCHAIN_PREFIX`/`CPU_TYPE`/`FPU_TYPE`/`LW_CFG_ARM64_PAGE_SHIFT`/`LW_CFG_CONTAINER_EN` 等）统一从 `.sycc-abi.json` 展开。
   - `sycc klib build` 将消费 Base 的 `abi_hash` 写入 `.sycc-klib.json` 的 `base_abi_hash`；`sycc bsp build` 与 `sycc bsp verify` 强校验 Base `libsylixos.a`/`symbol.{c,h}` 存在且每个绑定 klib 的 `base_abi_hash == base.abi_hash`（不匹配直接报错退出）。
   - BSP 构建在隔离 staging 中执行，屏蔽 `WORKSPACE_*` 环境变量，采用两步防竞态 Make（先 `-j1` 预生成 `config.h`/`bspVersion.h`/`symbol.c`，再并行 `all`），并默认开启 `-fmacro-prefix-map` 可复现路径重映射。
3. **分层依赖投影（`global` / `scoped`）**：
   - `noarch` 多架构包在 `_noarch_raw/` 共享原料缓存，避免跨平台重复下载；按三类布局（标准前缀、`*/install-sylixos/<PLAT>/`、RealEvo 工程快照）按平台投影，支持 `include_subdirs` / `exclude_include_subdirs` 过滤、缺失 `prefix=` 的 `.pc` 重写及 Base 系统库遮蔽检查。
   - `scope = "global"` 进入 wrapper `-isystem`/`-L`/`-Wl,-rpath-link`、`PKG_CONFIG_LIBDIR` 与 `CMAKE_FIND_ROOT_PATH`；`scope = "scoped"` 不进入全局搜索路径，仅导出 `SYCC_DEP_<ALIAS>_{ROOT,INCLUDE_DIR,LIB_DIR}` 给指定 CMake target（用 `find_library`/`find_path` 查找时须加 `NO_CMAKE_FIND_ROOT_PATH`），同时自动纳入 `sycc verify` 与 `sycc package` 符号闭包。
4. **Multicall Wrapper（`Standard` 与 `BasePassthrough` 双模式）**：
   - `bin/`：仅包含指向同一 `sycc` 二进制的带目标前缀软链（`<prefix>{gcc,g++,cc,c++,ar,ranlib,nm,strip}`）与行协议 `wrapper.cfg`，不创建无前缀短名并在物化时自动清理旧版遗留短名，避免 `PATH` 劫持 CMake `find_program(NAMES cc gcc clang)` 或宿主机代码生成器。按 `argv[0]` 走零参数解析热路径直接 `execvp`：
     - 编译期内置驱动 `ccache` 并自动注入 `CCACHE_BASEDIR`（支持跨 worktree 命中），自动跳过 `-v`/`-###`/`-H`、`CMakeScratch/TryCompile-` 与 `CCACHE_DISABLE=1`；归档工具转发 `gcc-ar`/`gcc-ranlib`/`gcc-nm` 支持 slim LTO。
     - **`Standard` 模式**（应用/共享库/内核模块，位于 `.sycc/out/profiles/<plat>-<mode>-<base_profile>-<hash>/`）：链接期接管 App/`.so`/`.ko` 模式转换，原生处理 `-static-libstdc++` / `-static-libgcc` 与 `--as-needed`，在 `-fvisibility=hidden` 下于临时副本中提升 `main` 导出可见性，并拦截 `--hash-style=gnu` 与 `--version-script`。
     - **`BasePassthrough` 模式**（Base/klib/BSP）：编译期透传上游命令并附加 `ccache`（带 `CCACHE_NOHASHDIR=1`）与 `-fmacro-prefix-map`；链接期直通真实驱动（不注入用户态 `-Wl,-shared`/`-lvpmpdm`/符号 rsp），并自动补齐上游 `library.mk` 漏传的 **multilib 链接标志**（X86_64 补 `-mno-red-zone -fno-short-enums`，ARM64 补 `-ffixed-x18 -fno-short-enums`），消除 `libvpmpdm.so`/`libstdc++.so` 因拾取默认 multilib 导致的 red-zone 或 `x18` 违规；输出为 `libstdc++.so`/`libstdcpp.so` 时自动将 `-lstdc++` 包裹为 `-Wl,-Bstatic -lstdc++ -Wl,-Bdynamic`。
   - `cmake/`：通过 `Platform/SylixOS-Initialize.cmake` 设置 `CMAKE_EFFECTIVE_SYSTEM_NAME="SyccSylixOS"` 与 `CMAKE_USER_MAKE_RULES_OVERRIDE` 绝对路径覆写，免疫系统目录残留 `Platform/SylixOS*.cmake` 的 `CMP0017` 劫持；强制 `CMAKE_SKIP_*RPATH=ON`，导出 `SYCC_{PLATFORM,ARCH,MODE,BASE_ROOT,PROFILE}` 与 `SYCC_DEP_*`（兼容 CMake 3.31 与 4.3+）。
   - `env.sh`：供 Autotools / Make / GYP 使用，导出工具路径、`PKG_CONFIG_LIBDIR`、`SYCC_*` 与 `SYCC_DEP_*`，不污染 `CFLAGS`/`LDFLAGS` 或宿主 `BUILD_CC`/`CC_FOR_BUILD`。
5. **`libstdc++.so` 防自引用空壳与 `symbol.{c,h,ld}` 一致性校验**：
   - 上游 `libstdc++.mk` 若未预删输出目录中的旧 `libstdc++.so` 且未强制静态拾取 `libstdc++.a`，重编时会链接自身产出 `DT_NEEDED: libstdc++.so`、导出符号 `<= 20` 的空壳。`sycc base build` 在 staging 中修补 `libstdc++.mk`（预删旧 `libstdc++.so`/`libstdcpp.so` 并静态拾取 `libstdc++.a`），配合 `BasePassthrough` 链接重写彻底防自引用。
   - `base build` 后置体检与 `base inspect` 强检 `libstdc++.so` 非自引用且必须导出 `__emutls_v._ZSt11__once_call`（ACOINFO GCC `<mutex>` emutls ABI 必需，缺失报 `missing-libstdcxx-emutls` Error），同时检查 `symbol.c` 无重复项、`symbol.h` `SYM_TABLE_SIZE` 匹配及 `symbol.ld` 覆盖全部 `symbol.c` 导出。
6. **`sycc verify` 6 大检查域与 `--base-self-check` 规则**：
   - 6 大检查域：`elf-format`（含 SysV `DT_HASH`、`main` 导出与 PLT/动态重定位 `R_*_NONE` 拦截：`plt-reloc-none` 对 `.rela.plt`/`.rel.plt` 中任意 `R_*_NONE` 无条件 `FAIL`，`dyn-reloc-none` 仅在 `DF_1_PIE` 下拦截 `.rela.dyn`/`.rel.dyn` 坍塌空槽，非 PIE `-shared` 产物中的 MIPS 索引 0 ABI 哨兵与 C-SKY/PowerPC 等 BFD ld 预分配空槽合法放行）、`host-pollution`、`no-symver`、`symbols`（含 `.so` 隐式 `libvpmpdm.so` 池、`global` + `scoped` 依赖传递闭包与未加载 `.ko` 精准归因）、`x86_64-abi`（零 red-zone + 64-bit `long double` + FPU ABI）、`arm64-abi`（LP64 + `x18` 保留寄存器扫描，stripped 产物精准豁免 `.text` 无入边内嵌 ASCII 串且保留 FDE 外零漏报 + FPU ABI）。
   - `--base-self-check`（专用于 Base 系统库自检，`base build` 后自动对 `libvpmpdm.so`/`libstdc++.so`/`libcextern.so` 执行）：
     - **绝不豁免硬性 ABI 与格式违规**：X86_64 `redzone-*`（`redzone-direct-rsp`/`redzone-rbp-oob`/`redzone-indirect-lea`）始终 `FAIL`；ARM64 强制开启 `x18` 扫描且严重度固定为 `FAIL`（覆盖 `--x18 warn|off`）；`elf-format`/`host-pollution`/`no-symver` 与自引用空壳均不豁免。
     - **仅在严格前置条件下将 3 类已知 Base 基线项记为 `INFO`**：
       1. `known-toolchain-ld80-baseline`：目标为 `libstdc++.so`/`libstdcpp.so` 且当前 `x86_64-sylixos-elf-gcc -print-multi-lib` 确认不含 `long-double-64` multilib 时，其工具链固有 80-bit `long double`（`ld80-math-stub`/`ld80-fldt`/`ld80-x87-ret`）记 `INFO`；
       2. `base-flat-runtime-symbol`：目标为 `libstdc++.so`/`libstdcpp.so` 且目标 Base `libcextern.so` 导出 `__mb_cur_max` 时，强导入 `__mb_cur_max` 记 `INFO`（SylixOS 扁平动态加载）；
       3. `base-symbol-ld-whitelisted`：目标为 `libcextern.so` 且未解析导入位于目标 Base `symbol.ld` 白名单内时记 `INFO`。

## SylixOS ABI 与工程避坑点

- **编译宏边界**：全架构编译期强制注入 `-fsigned-char -fno-short-enums`，绝不私自注入 `_GNU_SOURCE` 或 `LWIP_POSIX_SOCKETS_IO_NAMES=0`，需要时由项目配置显式传入。
- **App 与 `.so` 链接差异**：用户态 App 必须保持 `-Wl,-shared -fPIC -shared`（严禁切 `-pie`，否则内核直供符号会坍塌为 `R_*_NONE` 导致实板 `SIGILL`）、链接 `libvpmpdm.so` 且 `.dynsym` 导出 `main`；上游开启 `-fvisibility=hidden` 时，`sycc` wrapper 会在临时副本中自动提升 `main` 可见性（不修改原 `.o`，脱离 `sycc` 手工构建时需为 `main` 标注 `__attribute__((visibility("default")))`）；共享库 `.so` 严禁链接 `libvpmpdm.so`。
- **静态 C++ 运行时**：`-static-libstdc++` / `-static-libgcc`（CLI 或 profile `ldflags`）由 wrapper 原生接管，按 `-Wl,-Bstatic -lstdc++ -Wl,-Bdynamic -ldsohandle -lcextern`（及静态 `libgcc`）顺序闭合符号，并在默认系统库链接段启用 `--as-needed`（App 的 `-lvpmpdm` 保持 `--no-as-needed`）避免冗余 `DT_NEEDED`。x86-64 下对已 strip 且静态链接 `libstdc++` 的产物做 80-bit `long double` 扫描可能降级为告警，应在 strip 前运行 `sycc verify`（`sycc package` 已自动覆盖 strip 前/后检查）。
- **禁止叠加外层 `ccache`**：wrapper 已内置驱动 `ccache` 并自动注入 `CCACHE_BASEDIR` 支持跨 worktree 命中，同时自动跳过探针与 `CMakeScratch/TryCompile-`；不要在 CMake 或环境中额外叠加 `CMAKE_C_COMPILER_LAUNCHER=ccache` / `CMAKE_CXX_COMPILER_LAUNCHER=ccache`，否则外层看不到 wrapper 展开后的 ABI/Base 标志，易造成跨 Base 陈旧误命中并因 `CCACHE_DISABLE=1` 迫使内层跳过。
- **同名头依赖冲突隔离**：同时引入 OpenSSL / BoringSSL 等存在同名头文件的依赖时，将局部依赖设为 `scope = "scoped"`（或 `[deps.scoped_prefixes]`），在对应 CMake target 中引用 `SYCC_DEP_<ALIAS>_{ROOT,INCLUDE_DIR,LIB_DIR}`（调用 `find_library`/`find_path` 时须加 `NO_CMAKE_FIND_ROOT_PATH`），避免全局 `-isystem` 污染且自动保留 `verify`/`package` 符号闭包。
- **禁止 GNU 哈希与符号版本**：SylixOS 加载器仅支持 SysV `DT_HASH`，不支持 `--hash-style=gnu` 与 GNU `--version-script` 命名版本；wrapper 默认拦截，`verify` 的 `no-symver` 域二次核查。
- **核心架构 ABI 底线**：
  - ARM64 用户态强制 `-mstrict-align -ffixed-x18 -fno-omit-frame-pointer`；内核态 `.ko` 切 `-mgeneral-regs-only -mcmodel=large`。
  - x86-64 用户态强制 `-m64 -mhard-float -mlong-double-64 -mno-red-zone`；内核态 `.ko` 切 `-msoft-float -mno-sse* -mcmodel=large`。
- **Base 构建与板端部署避坑**：不要手工直接编源 Base（易触发 `gcc.mk` `./null` 残留、`makesymbol.sh` 宿主 `nm` / `$objsfile` 拼写错与 `libstdc++.so` 自引用空壳），统一通过 `sycc base build` 隔离构建；向板卡同步运行态文件时通过 `sycc deploy`（或 `sycc base deploy-list` 导出清单做外部分发）消费 `deploy/<PLAT>/<Profile>/`，切勿把 `.a`/`.h`/`symbol.*` 或历史遗留 `libstdcpp.so` 上传至板卡。
- **可选 `.ko` 符号**：`verify` 默认不纳入 `xsiipc.ko` 等可选模块符号，避免在未加载该模块的板卡上运行期报 `[ld] can not find symbol`；确认目标板已加载时，通过 `--allow-ko` 或 `.sycc/config.toml` `build.allow_ko` 显式放行。
- **CMake 4.x 与系统补丁残留**：`sycc` 通过 `SyccSylixOS` 与 `CMAKE_USER_MAKE_RULES_OVERRIDE` 免疫 `/usr/share/cmake-*/Modules/Platform/SylixOS*.cmake` 残留的 `CMP0017` 劫持；旧工程在 CMake 4.x 下传 `--policy-min 3.5`（或在 `[build.cmake].policy_version_minimum` 配置）；手工直接调用 `cmake` 仍可能受系统补丁干扰，优先使用 `sycc build` / `sycc cmake`。
- **Armory 规范**：`.sycc/ARMORY_README.md` 仅面向板端使用者，不写入项目内部构建步骤；正式版本采用 SemVer（上游移植推荐 `<上游核心版本>-sylixos.<N>`），默认拒绝 `+build-meta`，仅临时调试时显式传 `--allow-build-meta`。
