# sycc 底层机制与 SylixOS ABI 避坑点

## 底层解耦机制

1. **Base SDK 符号索引**：自动识别嵌套布局（`libsylixos/SylixOS` + `libcextern`）与扁平裸仓、单/多平台产物目录，兼容 UTF-8/GB18030，预检损坏系统库（如自引用 `libstdc++.so`）。一次性合成内核符号集 `K = symbol.c(去宏) ∪ symBsp ∪ symLibc ∪ symSmp(按 SMP/UP) ∪ --allow-ko`（默认不含 `xsiipc.ko`），产出 `app_symbols.rsp`、`so_symbols.rsp` 与 `verify-index.json` 供链接与离线校验共享。
2. **分层依赖投影（`global` / `scoped`）**：
   - `noarch` 多架构包在 `_noarch_raw/` 共享原料缓存，避免跨平台重复下载；按三类布局（标准前缀、`*/install-sylixos/<PLAT>/`、RealEvo 工程快照）按平台投影，支持 `include_subdirs` / `exclude_include_subdirs` 过滤、缺失 `prefix=` 的 `.pc` 重写及 Base 系统库遮蔽检查。
   - `scope = "global"` 进入 wrapper `-isystem`/`-L`/`-Wl,-rpath-link`、`PKG_CONFIG_LIBDIR` 与 `CMAKE_FIND_ROOT_PATH`；`scope = "scoped"` 不进入全局搜索路径，仅导出 `SYCC_DEP_<ALIAS>_{ROOT,INCLUDE_DIR,LIB_DIR}` 给指定 CMake target，同时自动纳入 `sycc verify` 与 `sycc package` 符号闭包。
3. **Multicall Wrapper（`.sycc/out/profiles/<plat>-<mode>-<base_profile>-<hash>/`）**：
   - `bin/`：指向同一 `sycc` 二进制的软链（`<prefix>{gcc,g++,ar,ranlib,nm,strip}` 及短名）与 `wrapper.cfg`；按 `argv[0]` 走零参数解析热路径直接 `execvp`：
     - 编译期内置驱动 `ccache` 并自动注入项目根为 `CCACHE_BASEDIR` 支持跨 worktree 复用，自动跳过 `-v`/`-###`/`-H`、`CMakeScratch/TryCompile-` 与 `CCACHE_DISABLE=1`。
     - 归档工具转发 `gcc-ar`/`gcc-ranlib`/`gcc-nm` 支持 slim LTO。
     - 链接期接管 App/`.so`/`.ko` 模式转换，原生处理 `-static-libstdc++` / `-static-libgcc` 与 `--as-needed`，在 `-fvisibility=hidden` 下自动提升临时副本中 `main` 的导出可见性，并拦截 `--hash-style=gnu` 与 `--version-script`。
   - `cmake/`：通过 `Platform/SylixOS-Initialize.cmake` 设置 `CMAKE_EFFECTIVE_SYSTEM_NAME="SyccSylixOS"` 与 `CMAKE_USER_MAKE_RULES_OVERRIDE` 绝对路径覆写，免疫系统目录残留 `Platform/SylixOS*.cmake` 的 `CMP0017` 劫持；强制 `CMAKE_SKIP_*RPATH=ON`，导出 `SYCC_{PLATFORM,ARCH,MODE,BASE_ROOT,PROFILE}` 与 `SYCC_DEP_*`（兼容 CMake 3.31 与 4.3+）。
   - `env.sh`：供 Autotools / Make / GYP 使用，导出工具路径、`PKG_CONFIG_LIBDIR`、`SYCC_*` 与 `SYCC_DEP_*`，不污染 `CFLAGS`/`LDFLAGS` 或宿主 `BUILD_CC`/`CC_FOR_BUILD`。
4. **`sycc verify` 6 大检查域**：`elf-format`（含 SysV `DT_HASH`、`main` 导出与 PLT/动态重定位 `R_*_NONE` 坍塌拦截 `plt-reloc-none`/`dyn-reloc-none`）、`host-pollution`、`no-symver`、`symbols`（含 `.so` 隐式 `libvpmpdm.so` 池、`global` + `scoped` 依赖传递闭包与未加载 `.ko` 精准归因）、`x86_64-abi`（零 red-zone + 64-bit `long double` + FPU ABI）、`arm64-abi`（LP64 + `x18` 保留寄存器扫描，stripped 产物精准豁免 `.text` 无入边内嵌 ASCII 串且保留 FDE 外零漏报 + FPU ABI）。

## SylixOS ABI 与工程避坑点

- **编译宏边界**：全架构编译期强制注入 `-fsigned-char -fno-short-enums`，绝不私自注入 `_GNU_SOURCE` 或 `LWIP_POSIX_SOCKETS_IO_NAMES=0`，需要时由项目配置显式传入。
- **App 与 `.so` 链接差异**：用户态 App 必须保持 `-Wl,-shared -fPIC -shared`（严禁切 `-pie`，否则内核直供符号会坍塌为 `R_*_NONE` 导致实板 `SIGILL`）、链接 `libvpmpdm.so` 且 `.dynsym` 导出 `main`；上游开启 `-fvisibility=hidden` 时，`sycc` wrapper 会在临时副本中自动提升 `main` 可见性（不修改原 `.o`，脱离 `sycc` 手工构建时需为 `main` 标注 `__attribute__((visibility("default")))`）；共享库 `.so` 严禁链接 `libvpmpdm.so`。
- **静态 C++ 运行时**：`-static-libstdc++` / `-static-libgcc`（CLI 或 profile `ldflags`）由 wrapper 原生接管，按 `-Wl,-Bstatic -lstdc++ -Wl,-Bdynamic -ldsohandle -lcextern`（及静态 `libgcc`）顺序闭合符号，并在默认系统库链接段启用 `--as-needed`（App 的 `-lvpmpdm` 保持 `--no-as-needed`）避免冗余 `DT_NEEDED`。x86-64 下对已 strip 且静态链接 `libstdc++` 的产物做 80-bit `long double` 扫描可能降级为告警，应在 strip 前运行 `sycc verify`（`sycc package` 已自动覆盖 strip 前/后检查）。
- **禁止叠加外层 `ccache`**：wrapper 已内置驱动 `ccache` 并自动注入 `CCACHE_BASEDIR` 支持跨 worktree 命中，同时自动跳过探针与 `CMakeScratch/TryCompile-`；不要在 CMake 或环境中额外叠加 `CMAKE_C_COMPILER_LAUNCHER=ccache` / `CMAKE_CXX_COMPILER_LAUNCHER=ccache`，否则外层看不到 wrapper 展开后的 ABI/Base 标志，易造成跨 Base 陈旧误命中并因 `CCACHE_DISABLE=1` 迫使内层跳过。
- **同名头依赖冲突隔离**：同时引入 OpenSSL / BoringSSL 等存在同名头文件的依赖时，将局部依赖设为 `scope = "scoped"`（或 `[deps.scoped_prefixes]`），在对应 CMake target 中引用 `SYCC_DEP_<ALIAS>_{ROOT,INCLUDE_DIR,LIB_DIR}`，避免全局 `-isystem` 污染且自动保留 `verify`/`package` 符号闭包。
- **禁止 GNU 哈希与符号版本**：SylixOS 加载器仅支持 SysV `DT_HASH`，不支持 `--hash-style=gnu` 与 GNU `--version-script` 命名版本；wrapper 默认拦截，`verify` 的 `no-symver` 域二次核查。
- **核心架构 ABI 底线**：
  - ARM64 用户态强制 `-mstrict-align -ffixed-x18 -fno-omit-frame-pointer`；内核态 `.ko` 切 `-mgeneral-regs-only -mcmodel=large`。
  - x86-64 用户态强制 `-m64 -mhard-float -mlong-double-64 -mno-red-zone`；内核态 `.ko` 切 `-msoft-float -mno-sse* -mcmodel=large`。
- **可选 `.ko` 符号**：`verify` 默认不纳入 `xsiipc.ko` 等可选模块符号，避免在未加载该模块的板卡上运行期报 `[ld] can not find symbol`；确认目标板已加载时，通过 `--allow-ko` 或 `.sycc/config.toml` `build.allow_ko` 显式放行。
- **CMake 4.x 与系统补丁残留**：`sycc` 通过 `SyccSylixOS` 与 `CMAKE_USER_MAKE_RULES_OVERRIDE` 免疫 `/usr/share/cmake-*/Modules/Platform/SylixOS*.cmake` 残留的 `CMP0017` 劫持；旧工程在 CMake 4.x 下传 `--policy-min 3.5`（或在 `[build.cmake].policy_version_minimum` 配置）；手工直接调用 `cmake` 仍可能受系统补丁干扰，优先使用 `sycc build` / `sycc cmake`。
- **Armory 规范**：`.sycc/ARMORY_README.md` 仅面向板端使用者，不写入项目内部构建步骤；正式版本采用 SemVer（上游移植推荐 `<上游核心版本>-sylixos.<N>`），默认拒绝 `+build-meta`，仅临时调试时显式传 `--allow-build-meta`。
