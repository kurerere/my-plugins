# sycc 交叉编译、离线校验与打包发布

`sycc` 为 SylixOS 应用、共享库与内核模块交叉编译、离线 ELF/ABI 校验、`.rlproject` 迁移与 Armory 打包发布的首选工具（单二进制，不依赖 `.realevo/` 工作区且不改动系统 CMake 目录）。移植差异见 [porting.md](porting.md)，旧 `.rlproject` 工程回退见 [realevo-stream.md](realevo-stream.md)，制品检索与远端安装见 [armory.md](armory.md)，板端部署与调试见 [board.md](board.md) 和 [gdb.md](gdb.md)。

## 四层解耦模型

1. 工具链与 12 架构 ABI 注册表：内置 12 套 SylixOS ELF 架构（13 套 GCC 交叉工具链、64 条标准平台）的编译与链接 ABI 规则，自动定位 `/opt/acoinfo/realevo-stream/compiler`、`SYCC_COMPILER_ROOT` 或 `PATH` 中的交叉工具链。
2. 只读 Base SDK 视图与统一符号索引：自动识别嵌套布局（`libsylixos/SylixOS` + `libcextern`）与扁平裸仓、单/多平台产物目录，兼容 UTF-8/GB18030，预检损坏系统库（如自引用 `libstdc++.so`）。一次性合成内核符号集 `K = symbol.c(去宏) ∪ symBsp ∪ symLibc ∪ symSmp(按 SMP/UP) ∪ --allow-ko`（默认不含 `xsiipc.ko`），产出 `app_symbols.rsp`、`so_symbols.rsp` 与 `verify-index.json` 供链接与离线校验共享。
3. 可选只读第三方依赖前缀：按需经 `--dep-prefix`、本机别名或 `sycc dep fetch` 挂载，自动重定位 `.pc` 路径并检查是否遮蔽 Base 系统 `.so`，不写脏共享 rootfs。
4. 工程本地内容寻址 Profile 与 Multicall Wrapper：按 `(platform, mode, base, build_profile, deps, allow_ko, ccache)` 生成独立目录（默认 `.sycc/out/<profile>-<hash>/`），支持 `git worktree` 并发构建：
   - `bin/`：指向同一 `sycc` 二进制的软链（`<prefix>{gcc,g++,ar,ranlib,nm,strip}` 及短名）与 `wrapper.cfg`；按 `argv[0]` 走零参数解析热路径直接 `execvp`，编译期内置驱动 `ccache`，归档工具转发 `gcc-ar`/`gcc-ranlib`/`gcc-nm` 支持 slim LTO，链接期接管 App/`.so`/`.ko` 模式转换并拦截 `--hash-style=gnu` 与 `--version-script`。
   - `cmake/`：内嵌 `Platform/SylixOS*.cmake` 与自包含 `toolchain.cmake`（默认 `CMAKE_TRY_COMPILE_TARGET_TYPE=EXECUTABLE` + `CMAKE_SKIP_RPATH=ON`，兼容 CMake 3.31 与 4.3+）。
   - `env.sh`：供 Autotools / Make / GYP 使用，仅导出工具路径与 `PKG_CONFIG_LIBDIR`，不污染 `CFLAGS`/`LDFLAGS` 或宿主 `BUILD_CC`/`CC_FOR_BUILD`。

## 目录布局与本机配置

工程侧低侵入布局（`.sycc/`）：

```text
.sycc/
├── config.toml        # 工程构建、依赖、校验与 [[armory]] 打包配置（禁止宿主机绝对路径）
├── SYLIXOS.md         # 面向维护者与 Agent 的移植与构建记录（不入 Armory 包）
├── ARMORY_README.md   # 面向板端使用者的包说明（打包时直接作为包内 README.md）
└── out/               # 本地 profile、build、install 与 dist 产物（加入 .gitignore）
```

安装与本机配置：

- 二进制默认位于 `~/.local/bin/sycc`（由源码仓 `cargo build --release` 后安装）。
- 本机配置位于 `~/.config/sycc/config.toml`（可通过 `SYCC_CONFIG` 或 `XDG_CONFIG_HOME` 覆盖），集中管理 `default_base`、`compiler_root`、`extra_compiler_roots`、`cache_dir`、`ccache`、`armory_bin`、`[bases]` 别名与 `[dep_prefixes.<alias>]` 架构路径映射，避免在代码仓写死宿主机路径：

```toml
default_base = "lts365"
compiler_root = "/opt/acoinfo/realevo-stream/compiler"
ccache = "auto"

[bases]
lts365 = "/path/to/base-lts365"
ecs390 = "/path/to/base-ecs390"

[dep_prefixes.vsoa]
ARM64_GENERIC = "/path/to/vsoa-arm64"
X86_64 = "/path/to/vsoa-x86_64"
```

- 参数优先级：`CLI > 环境变量（SYCC_BASE 等）> .sycc/config.toml > ~/.config/sycc/config.toml`。

## 核心子命令

构建类命令（`env`、`cmake`、`run`）共用 profile 选项：`--arch <plat>`、`--base <base>`、`--profile release|debug`、`--mode user|ko`、`--dep-prefix <dir|alias>`（可重复）、`--allow-ko <ko>`（可重复）、`--out-dir <dir>`、`--no-ccache`。

### 环境检查与 Base 对比

```bash
sycc doctor [--json]
sycc targets [--all] [--json]
sycc base inspect <base> [--arch <plat>] [--profile release|debug] [--json]
sycc base diff <base-a> <base-b> [--arch <plat>] [--profile release|debug] [--json]
```

- `doctor` 检查 13 套交叉工具链、`armory`、`ccache`、CMake 版本与系统目录 `SylixOS*.cmake` 补丁残留、`strace`、`sydb`。
- `targets` 默认列出各架构代表平台（`ARM64_GENERIC` 与 `X86_64` 为一等平台），`--all` 展开全部 64 条标准平台及 Armory 架构名映射。
- `base inspect` / `base diff` 用于核查 Base 健康度、导出符号数量以及跨版本（如 LTS 3.6.5 与 ECS 3.9.0）内核与系统库符号差集。

### 工程初始化与迁移

```bash
sycc init [--name <name>] [--kind app|lib|ko|mixed] [--build-system cmake|autotools|make|gyp|custom] [--arch <plat>...] [--force]
sycc migrate [--dir <path>] [--force] [--remove-legacy] [--json]
```

- `init` 在当前目录生成 `.sycc/{config.toml,SYLIXOS.md,ARMORY_README.md}` 骨架，`--arch` 可重复传入多个平台。
- `migrate` 从 `.rlproject/` 与 `.armoryrc.json` / `armory.json` 迁移至 `.sycc/`，默认保留旧文件；构建与校验通过后再按需传 `--remove-legacy` 清理。

### 构建与环境导出

```bash
sycc env [profile 选项] [--shell|--explain|--json]
sycc cmake [profile 选项] [--cmake-bin <path>] [--policy-min <ver>] [--build-dir <dir>] [-- <cmake 参数>...]
sycc run [profile 选项] -- <命令>...
```

- `env --shell` 输出可直接 `eval` 的 `env.sh` 导出；`env --explain` 打印工具链、头文件目录、库目录、符号 rsp 与 `toolchain.cmake` 完整展开结果。
- `cmake` 配置阶段自动注入 `CMAKE_TOOLCHAIN_FILE`、`CMAKE_BUILD_TYPE` 及 `.sycc/config.toml` 中的 `[build.cmake]` 参数；传入 `--build` / `--install` 等非配置动作时直接透传（`--install` 未传 `--prefix` 且未设 `DESTDIR`、且缓存安装前缀为 `/usr/local` 等目标根路径时自动设置 `DESTDIR` 至本地安装目录，避免写入宿主机）。CMake 4.x 下旧上游工程可传 `--policy-min 3.5`。
- `run` 在隔离交叉环境下执行 Make / Autotools / GYP / 自定义脚本：设置 `PATH`、`CC/CXX/AR/RANLIB/NM/STRIP`、`PKG_CONFIG_LIBDIR` 并清除 `PKG_CONFIG_PATH`，同时保留宿主机 `BUILD_CC`/`CC_FOR_BUILD` 与 `BUILD_CXX`/`CXX_FOR_BUILD`。

### 第三方只读依赖

```bash
sycc dep fetch <@scope/pkg@ver> --arch <plat> [--repo <alias>] [--cache-dir <dir>]
sycc dep inspect <dir> [--base <base>] [--arch <plat>] [--profile release|debug] [--json]
```

- `dep fetch` 经 `armory get` 拉取 `-devel` 包至只读缓存并重定位 `.pc` 路径（缺 `@ver` 时默认 `latest`），stdout 输出可直接传给 `--dep-prefix` 的目录路径。
- `dep inspect` 检查依赖前缀中的 include/lib/pkgconfig/cmake 布局及是否遮蔽 Base 系统 `.so`。

### 离线 ELF/ABI 校验

```bash
sycc verify [targets...] [--base <base>] [--arch <plat>] [--profile release|debug] \
  [--dep-prefix <dir|alias>...] [--allow-ko <ko>...] [--compare-base <base>...] \
  [--kind auto|app|so|ko] [--x18 warn|fail|off] [--fast] [--strict] [--json]
```

- 省略 `targets` 时自动读取 `.sycc/config.toml` 的 `[verify].targets`。
- 覆盖 6 个检查域：`elf-format`（含 `main` 导出与 PLT/动态重定位 `R_*_NONE` 坍塌拦截 `plt-reloc-none`/`dyn-reloc-none`）、`host-pollution`、`no-symver`、`symbols`（含 `.so` 隐式 `libvpmpdm.so` 池、依赖传递闭包与未加载 `.ko` 精准归因）、`x86_64-abi`（零 red-zone + 64-bit `long double` + FPU ABI）、`arm64-abi`（LP64 + `x18` 保留寄存器扫描 + FPU ABI）。
- `--compare-base` 可同时对照多套 Base 检查跨版本符号兼容；`--fast` 跳过耗时的指令级扫描（red-zone / 80-bit `long double` / `x18`）；`--strict` 将所有 `WARN` 升级为 `FAIL`。

### Armory 打包与发布

```bash
sycc package [--arch <plat>...] [--base <base>] [--profile release|debug] [--dep-prefix <dir|alias>...] \
  [--out-dir <dir>] [--package <name>...] [--version <ver>] [--skip-verify] [--allow-build-meta] [--json]
sycc publish <armory.json|dir> [--repo <alias>] [--access public|visible|private] \
  [--dry-run] [--force] [--tag <tag>...] [--no-verify-info] [--json]
```

- `package` 按 `.sycc/config.toml` 中 `[[armory]]` 的显式白名单在临时 staging 目录打包可复现 USTAR `.tar.gz`（支持 `SOURCE_DATE_EPOCH`），保留原构建目录未剥离符号的 ELF 供 GDB 使用；默认自动执行 strip 前校验、交叉 `strip`（校验 `PT_LOAD` 段哈希不变）、strip 后校验及沙箱解压后校验，输出干净的 `armory.json`、`README.md` 与 `SHA256SUMS`。
- `publish` 要求 `armory >= 2.2.0`，强制先执行 `armory publish --dry-run --json --no-input` 预检，默认拒绝覆盖已有版本，发布后默认回查远端 `armory info`（`--no-verify-info` 跳过）。实际发布须先获授权。

## 诊断与环境变量排错

| 环境变量 | 作用与使用场景 |
| --- | --- |
| `SYCC_TRACE=1` | wrapper 向 stderr 打印 `[sycc-trace] mode=... cmd=...`，核对重写后的真实工具链路径与编译/链接参数 |
| `SYCC_TARGET_KIND=app\|so\|ko\|raw` | 强制覆盖链接模式识别（`so` 同 `shared`，`ko` 同 `kernel`）；`raw` 完全透传原参数不做改写，用于非标准构建脚本误判或特殊探测命令 |
| `SYCC_ALLOW_ANON_VERSION_SCRIPT=1` | 仅在确认上游 `--version-script` 为纯匿名本地符号隐藏脚本（无 GNU 符号版本节点）时放行 |
| `SYCC_NO_CCACHE=1` | 单次禁用 wrapper 内置 `ccache` |
| `SYCC_BASE` / `SYCC_CONFIG` / `SYCC_COMPILER_ROOT` | 覆盖默认 Base、本机配置文件路径与交叉工具链根目录 |

## SylixOS ABI 与 Armory 避坑点

- **编译宏边界**：全架构编译期强制注入 `-fsigned-char -fno-short-enums`，绝不私自注入 `_GNU_SOURCE` 或 `LWIP_POSIX_SOCKETS_IO_NAMES=0`，需要时由项目配置显式传入。
- **App 与 `.so` 链接差异**：用户态 App 必须保持 `-Wl,-shared -fPIC -shared`（严禁切 `-pie`，否则内核直供符号会坍塌为 `R_*_NONE` 导致实板 `SIGILL`）、链接 `libvpmpdm.so` 且 `.dynsym` 导出 `main`；上游开启 `-fvisibility=hidden` 时，`sycc` wrapper 会在临时副本中自动提升 `main` 可见性（不修改原 `.o`，脱离 `sycc` 手工构建时需为 `main` 标注 `__attribute__((visibility("default")))`）；共享库 `.so` 严禁链接 `libvpmpdm.so`。
- **禁止 GNU 哈希与符号版本**：SylixOS 加载器仅支持 SysV `DT_HASH`，不支持 `--hash-style=gnu` 与 GNU `--version-script` 命名版本；wrapper 默认拦截，`verify` 的 `no-symver` 域二次核查。
- **核心架构 ABI 底线**：
  - ARM64 用户态强制 `-mstrict-align -ffixed-x18 -fno-omit-frame-pointer`；内核态 `.ko` 切 `-mgeneral-regs-only -mcmodel=large`。
  - x86-64 用户态强制 `-m64 -mhard-float -mlong-double-64 -mno-red-zone`；内核态 `.ko` 切 `-msoft-float -mno-sse* -mcmodel=large`。
- **strip 与静态 `libstdc++`**：x86-64 下对已 strip 且静态链接 `libstdc++` 的产物做 80-bit `long double` 扫描可能降级为告警，应在 strip 前执行 `sycc verify`（`sycc package` 已自动覆盖 strip 前/后检查）。
- **可选 `.ko` 符号**：`verify` 默认不纳入 `xsiipc.ko` 等可选模块符号，避免在未加载该模块的板卡上运行期报 `[ld] can not find symbol`；确认目标板已加载时，通过 `--allow-ko` 或 `.sycc/config.toml` `build.allow_ko` 显式放行。
- **CMake 4.x 与系统补丁残留**：CMake 4.x 移除了 `< 3.5` 兼容策略，旧工程使用 `sycc cmake --policy-min 3.5`；若 `sycc doctor` 报告 `/usr/share/cmake-*/Modules/Platform/SylixOS*.cmake` 残留，注意手工调用 `cmake` 可能受旧补丁干扰，优先经 `sycc cmake` 构建。
- **Armory 规范**：`.sycc/ARMORY_README.md` 仅面向板端使用者，不写入项目内部构建步骤；正式版本默认拒绝 `+build-meta`（见 [armory.md](armory.md) SemVer 约定），仅临时调试时显式传 `--allow-build-meta`。
