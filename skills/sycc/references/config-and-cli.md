# sycc 配置、子命令与排错

## 本机配置

本机配置 `~/.config/sycc/config.toml` 集中管理 `default_base`、`default_device`、`compiler_root`、`extra_compiler_roots`、`toolchain_order`、`[toolchains.<name>]`、`[profiles.<name>]`、`compiler`、`linker`、`toolchain`、`clang_bin`、`clangxx_bin`、`lld_bin`、`mold_bin`、`cache_dir`、`ccache`、`ccache_bin`、`armory_bin`、`[bases]` 别名、`[devices.<name>]` 开发板 FTP 连接参数与 `[dep_prefixes.<alias>]` 架构路径映射，避免在代码仓写死宿主机路径（`sycc base register` 与 `sycc device add/rm` 可原子写入，不生成 `.bak`；旧配置文件中的历史 `transport`/`sydb_*` 键会被静默忽略并在下次写回时自动清理）：

```toml
default_base = "lts365"
default_device = "pi5"
compiler_root = "/opt/acoinfo/realevo-stream/compiler"
ccache = "auto"
compiler = "gcc"               # 可选：gcc（默认）| clang
linker = "auto"                # 可选：auto（默认）| gnu | lld | mold
toolchain = "acoinfo"          # 可选：逻辑工具链槽位名
clang_bin = "/usr/bin/clang"   # 可选：省略时按 SYCC_CLANG_BIN > PATH 自动发现
clangxx_bin = "/usr/bin/clang++"
lld_bin = "/usr/bin/ld.lld"
mold_bin = "/home/user/.local/bin/mold" # 可选：省略时按 SYCC_MOLD_BIN > SYLIXOS_MOLD > ~/.local/bin/mold > PATH 自动发现

[profiles.dev]                 # 可选：本机按 profile 覆写（沿工程 inherits 链生效）
compiler = "clang"
linker = "lld"
toolchain = "acoinfo"

[profiles.dev_gcc_mold]
compiler = "gcc"
linker = "mold"
toolchain = "acoinfo"

[profiles.prod]
compiler = "gcc"
linker = "gnu"
toolchain = "acoinfo"

[toolchains.realevo-alt]       # 可选：管理多版本官方 RealEvo GCC 或其他兼容工具链槽位
root = "/path/to/another-realevo/compiler"

[bases]
lts365 = "/path/to/base-lts365"
ecs390 = "/path/to/base-ecs390"

[devices.pi5]
host = "10.12.8.189"
platform = "ARM64_GENERIC"

[dep_prefixes.vsoa]
ARM64_GENERIC = "/path/to/vsoa-arm64"
X86_64 = "/path/to/vsoa-x86_64"
```

- `toolchain_order`、`toolchain`、`[profiles.<name>]` 与 `[toolchains.<name>]` 均为可选项：`acoinfo` 是内置保留槽位名，指向 `compiler_root` / `extra_compiler_roots` / `PATH` 中的官方 ACOINFO GCC；自定义槽位通过 `root` + `dir_suffix` 或 `arch_dirs` 定位工具链，按架构未覆盖或槽位残缺时自动回退后续槽位直至 `acoinfo`。
- `clang_bin` / `clangxx_bin` / `lld_bin` 省略时按 `SYCC_CLANG_BIN > PATH` 自动发现，并经 `clang -print-prog-name` 与同目录探查 `clang++`、`ld.lld`、`llvm-ar`、`llvm-ranlib`、`llvm-nm` 与 `LLVMgold.so`。
- `mold_bin` 省略时按 `SYCC_MOLD_BIN > SYLIXOS_MOLD > ~/.local/bin/mold > PATH（mold/ld.mold） > /usr/local/bin/mold > /usr/bin/mold` 自动发现（防自循环校验）。
- `compiler`、`linker` 与 `toolchain_order` 在 `base` / `klib` / `bsp` 工程中自动忽略，内核工程固定使用原版 ACOINFO GCC + GNU `ld`。

## 工程配置（`.sycc/config.toml`）

`[project].kind` 支持 `app | lib | ko | mixed | base | klib | bsp`。除 `board_path`（板端绝对路径）外，所有工程配置中的目录与路径均禁止写宿主机绝对路径。

### 应用 / 共享库 / 内核模块工程（命名多 Profile 与分层依赖）

```toml
[project]
name = "demo-app"
version = "1.0.0"
kind = "app"                 # app | lib | ko | mixed
build_system = "cmake"       # cmake | autotools | make | gyp | custom
base = "lts365"

[build]
default_profile = "dev"
out_dir = ".sycc/out"
install_prefix = "/apps/demo-app"   # 单一真相源：联动 install、package 与 deploy 默认板端路径
strip = false
compiler = "gcc"                    # 可选：gcc | clang
linker = "auto"                     # 可选：auto | gnu | lld
toolchain = "gcc14"                 # 可选：仅允许逻辑槽位名（禁路径分隔符与绝对路径）

[deploy]
# 可选：dest = "/tmp/demo"、include = [...]、exclude = ["*.debug"]、files = [{ src = "...", dst = "/...", mode = "0755" }]
exclude = ["*.debug"]

[deps]
prefixes = ["libarchive"]
scoped_prefixes = { boringssl = "third_party/boringssl" }

[[deps.armory_devel]]
name = "@sylixos-middleware/openssl-devel"
version = "^1.1.1"           # 精确版本、SemVer 范围或 "latest"
alias = "openssl"
scope = "scoped"             # "global"（默认）或 "scoped"
include_subdirs = ["openssl"]
exclude_include_subdirs = ["crypto", "internal"]

[profiles.dev]
base_profile = "release"     # release | debug
cmake_build_type = "Release"

[profiles.test]
inherits = "dev"             # 可继承命名 profile 或内置 release/debug
build_dir = "build-test"     # 相对 .sycc/out/<PLATFORM>/<profile>/
install_dir = "install-test"
[profiles.test.cmake_defines]
ENABLE_TESTS = "ON"
[profiles.test.deps]         # 与全局 [deps] 合并，同 (name, alias) 覆盖
prefixes = ["gtest"]

[profiles.prod]
base_profile = "release"
cmake_build_type = "Release"
strip = true
compiler = "clang"                  # 支持 inherits 继承与按 profile 覆写
linker = "auto"
toolchain = "gcc14"
[profiles.prod.cmake_defines]
USE_LTO = "ON"

[[armory]]
name = "@cloudnative/demo-app"
kind = "runtime"
profile = "prod"             # 显式绑定打包与校验所用的命名 profile
include = ["apps/demo/demo-app"]
```

- 命名 profile 还支持 `compiler`、`linker`、`toolchain`、`cmake_args`、`cflags`/`cxxflags`/`ldflags` 与 `env`；`inherits` 链按父到子合并（检测循环继承）。`base` / `klib` / `bsp` 工程严禁在 `[build]` 或 `[profiles.<name>]` 中配置 `compiler = "clang"` 或 `toolchain`（配置校验直接拒绝）。
- `scoped` 依赖导出变量名为 `SYCC_DEP_<ALIAS>_{ROOT,INCLUDE_DIR,LIB_DIR}`（`<ALIAS>` 取 `alias` 或包名去 `@scope/` 与 `-devel` 后转大写下划线）。
- 未定义命名 profile 且仅用内置 `release|debug` 时，产物位于 `.sycc/out/{build,install}/<profile_name>/`。

### Base / klib / BSP 工程配置

#### `kind = "base"`（`[base_build]`）

```toml
[project]
name = "sylixos-base-64k"
version = "3.6.5"
kind = "base"
build_system = "make"

[base_build]
source_dir = "."
out_dir = ".sycc/out/base"
page_shift = 16              # 可选：12 | 14 | 16（ARM64 页大小）
container_en = true          # 可选：true 时同时写 LW_CFG_OVERLAYFS_EN = 1
with_middlewares = ["zlib", "openssl"]
register_alias = "lts365-64k"

[base_build.extra_make_vars]
BUILD_LITE_TARGET = "0"

[base_build.deploy]
enabled = true

[[base_build.deploy.rules]]
source = "libsylixos/custom_tool"
board_path = "/usr/bin/custom_tool"
category = "builtin-app"

[[base_build.deploy.rules]]
pattern = "*.debug"
exclude = true
```

| 字段 | 类型 / 默认值 | 说明 |
| --- | --- | --- |
| `base_build.source_dir` | `string`（`"."`） | 源 Base 相对路径（严格只读，不可为宿主机绝对路径） |
| `base_build.out_dir` | `string`（`".sycc/out/base"`） | 隔离构建输出相对路径 |
| `base_build.page_shift` | `12 \| 14 \| 16`（可选） | 覆写 staging 内 `LW_CFG_ARM64_PAGE_SHIFT` |
| `base_build.container_en` | `bool`（可选） | 覆写 `LW_CFG_CONTAINER_EN`（`true` 时同步启用 `LW_CFG_OVERLAYFS_EN`） |
| `base_build.with_middlewares` | `string[]`（`[]`） | 启用的中间件：`zlib`/`libreadline`/`openssl`/`libarchive`/`libsqlite3`/`libcurl`/`openssh`（自动按 DAG 解析依赖） |
| `base_build.extra_make_vars` | `table`（`{}`） | 透传给 Make 的附加 `K=V` 变量 |
| `base_build.register_alias` | `string`（可选） | 构建完成后自动注册到 `~/.config/sycc/config.toml` 的别名 |
| `base_build.deploy.enabled` | `bool`（`true`） | 是否生成板端部署视图 `deploy/<PLAT>/<Profile>/` 与 `deploy-manifest.json` |
| `[[base_build.deploy.rules]]` | 对象数组 | `source` 或 `pattern` 必填其一（支持 `*`/`?` 及 `comp/file`）；可选 `component`、`category`（`syslib\|kernel-module\|builtin-app\|ecs\|middleware\|config`）；`exclude = true` 时排除，否则 `board_path` 必填且须以 `/` 开头无 `..`（支持 `{name}` 或以 `/` 结尾自动拼文件名） |

#### `kind = "klib"`（`[klib]`）

```toml
[project]
name = "liblicense-sdk"
version = "1.0.0"
kind = "klib"
build_system = "make"
base = "ecs390"

[klib]
name = "license_sdk"
kind = "prebuilt-unpack"     # "source"（默认）| "prebuilt-unpack"
source_dir = "."
out_dir = ".sycc/out/klib"
include_dirs = ["sdk"]
archive_globs = ["*.a"]

[klib.extra_make_vars]
DEBUG_LEVEL = "0"
```

| 字段 | 类型 / 默认值 | 说明 |
| --- | --- | --- |
| `klib.name` | `string`（默认推断） | klib 标识符（写入 `.sycc-klib.json`） |
| `klib.kind` | `source \| prebuilt-unpack`（`source`） | `source` 在隔离 staging 源码编译（如 `libdrv_linux_compat`）；`prebuilt-unpack` out-of-tree 解包预编 `.a` 为 `.o`（如 `liblicense_sdk`） |
| `klib.source_dir` / `out_dir` | `string`（`"."` / `".sycc/out/klib"`） | 源码目录与输出目录（相对路径） |
| `klib.include_dirs` | `string[]`（`[]`） | 导出给 BSP 的头目录（相对路径） |
| `klib.archive_globs` | `string[]`（`[]`） | 收集或解包 `.a` 的通配符过滤器 |
| `klib.extra_make_vars` | `table`（`{}`） | 附加 Make 变量 |

#### `kind = "bsp"`（`[bsp]` 与 `[bsp.post_build]`）

```toml
[project]
name = "bsp-xs2"
version = "1.0.0"
kind = "bsp"
build_system = "make"
base = "lts365-64k"

[bsp]
board = "XSpirit2"
source_dir = "SylixOS"
out_dir = ".sycc/out/bsp"
reproducible_prefix_map = true

[bsp.klibs]
compat = "deps/compat"       # dep_prefixes 别名或仓库相对目录/清单

[bsp.extra_make_vars]
BSP_CFG_RAM_BASE = "0x00200000"

[bsp.post_build]
command = ["python3", "SylixOS/tools/make-boot-image.py", "{bin}", "{dtb}", "{out_dir}/bspXSpirit2-boot.bin"]
[bsp.post_build.env]
TARGET_BOARD = "{board}"
```

| 字段 | 类型 / 默认值 | 说明 |
| --- | --- | --- |
| `bsp.board` | `string`（可选） | 板型名；未设时自动从 `Makefile`（`BOARD_LIST`/`BOARD=`）、`config.mk` 或唯一 `SylixOS/bsp/<board>` 推断 |
| `bsp.source_dir` / `out_dir` | `string`（`"."` / `".sycc/out/bsp"`） | 源码与输出相对路径 |
| `bsp.klibs` | `table`（`{}`） | `<name> = "<alias 或相对路径>"`，可绑定目录或 `.sycc-klib.json`，注入 `SYCC_KLIB_<NAME>_DIR`（含 `compat`/`license` 对应约定变量） |
| `bsp.extra_make_vars` | `table`（`{}`） | 附加 Make 变量 |
| `bsp.reproducible_prefix_map` | `bool`（`true`） | 通过 `-fmacro-prefix-map` 将源码/Base/klib 绝对路径映射为 `/sycc-bsp/<board>`、`/sycc-base`、`/sycc-klib/<name>` |
| `bsp.post_build.command` / `env` | `string[]` / `table` | 构建后镜像打包命令与环境变量，支持 7 个占位符：`{elf}`、`{bin}`、`{dtb}`（引用但未产出时报错）、`{out_dir}`、`{board}`、`{platform}`、`{profile}`（小写） |

## 核心子命令

应用/库/内核模块构建与环境类命令（`build`、`env`、`compile-db`、`cmake`、`run`）共用 profile 选项：`--platform <plat>`（别名 `--arch`，支持 `arm64`/`x64` 简写或 `sycc targets` 标准名）、`--base <base>`、`--profile <name>`（内置 `release|debug` 或命名 `[profiles.<name>]`）、`--mode user|ko`、`--compiler gcc|clang`、`--linker auto|gnu|lld`、`--toolchain <name>`（仅逻辑名）、`--dep-prefix <dir|alias>`（可重复）、`--allow-ko <ko>`（可重复）、`--out-dir <dir>`、`--no-ccache`。

参数优先级：`CLI（--compiler / --linker / --toolchain / --base 等）> 环境变量（SYCC_BASE / SYCC_COMPILER / SYCC_LINKER / SYCC_TOOLCHAIN 等）> 工程 [profiles.<name>] > 工程 [build] / .sycc/config.toml > 本机 ~/.config/sycc/config.toml [profiles.<name>]（沿 inherits 链） > 本机顶层配置 > toolchain_order / 默认`。

### 环境体检与平台查询

```bash
sycc doctor [--json]
sycc targets [--all] [--json]
```

- `doctor` 检查：
  - 13 套交叉工具链（按 `toolchain_order` 展示生效版本、来源槽位、`origin` 与架构级回退状态），配置 `toolchain_order` 时额外运行 `toolchain-legacy` 核验 `base`/`klib`/`bsp` 所需原版 ACOINFO GCC 是否可用；
  - 通过扫描 `cc1` 二进制中的 `ACOINFO_DOCKER_LICENSE` 精准区分商业版与自建开源版：仅对商业版强检物理实路径 `/compiler/` 与 `lcsproxy` SysV SHM `0x348651fe`（`lcs_type=server` 且检测到 `senseshield`/`virboxlcc` 时记 `INFO` 提示可安全卸载）；自建开源版豁免 `/compiler/` 路径校验，纯开源环境无 SHM 降级为 `INFO`；
  - 一等架构零落盘 `cc1` 探针（`-x c -c - -o /dev/null`）；宿主机 `clang`、`ld.lld`、`LLVMgold.so`（`clang/llvm-gold`）、`llvm-ar`/`llvm-ranlib`/`llvm-nm`、可选 `mold` 链接器（`linker/mold`，配置了 `linker = "mold"` 时缺失报 `FAIL`）与 ARM64/X86_64 Clang 零落盘交叉编译探针；
  - `armory`（探测 `--json`/`--no-input`/`--dry-run` 能力）、`ccache`、CMake 版本与系统目录 `SylixOS*.cmake` 补丁残留、`dtc`、`strace` 以及本机 `[bases]` 和当前工程 `.sycc/config.toml`。
- `targets` 默认列出各架构代表平台（`ARM64_GENERIC` 与 `X86_64` 为一等平台），`--all` 展开全部 64 条标准平台及 Armory 架构名映射。

### Base 隔离构建、管理与部署清单

```bash
sycc base build [source_dir] [--out-dir <dir>] [--arch|--platform <plat>...] [--profile release|debug] \
  [-j|--jobs N] [--page-shift 12|14|16] [--container-en|--no-container-en] [--with-middleware <name>...] \
  [--make-var K=V...] [--register <alias>] [--set-default] [--no-ccache] [--skip-deploy] \
  [--legacy-single-layout] [--keep-staging] [--clean-staging] [--skip-verify] [--verbose] [--json]
sycc base register <alias> <path> [--default] [--json]
sycc base unpack <archive> [--dest <dir>] [--strip-components N] [--no-normalize-crlf] [--force] \
  [--register <alias>] [--default] [--json]
sycc base inspect <base> [--arch <plat>] [--profile <name>] [--json]
sycc base diff <base-a> <base-b> [--arch <plat>] [--profile <name>] [--json]
sycc base deploy-list <base> [--platform <plat>|--arch <arch>] [--profile <name>] [--component <name>] \
  [--category syslib|kernel-module|builtin-app|ecs|middleware|config] [--include-unmapped] [--json]
```

- `base build`：只读消费源 Base，在隔离 staging 内自动归一化 CRLF 并修补 `gcc.mk`/`mktemp/libsylixos.mk`/`makesymbol.sh`/`libstdc++.mk`，按组件及中间件 DAG 并发构建，输出规范多平台布局（`--legacy-single-layout` 回退单平台）、`.sycc-base.json`、`.sycc-abi.json` 及部署视图（`--skip-deploy` 跳过）；默认运行构建后健康检查与 `--base-self-check`（`--skip-verify` 跳过）；`--set-default` 需配 `--register` 或 `base_build.register_alias`。
- `base register`：校验 Base 并原子更新 `~/.config/sycc/config.toml`（不产生 `.bak`）。
- `base unpack`：安全解压离线 Base 压缩包（拦截路径穿越），默认将 `.mk`/`.sh` 的 CRLF 归一化为 LF，可选注册别名（`--default` 需配 `--register`）。
- `base inspect` / `base diff`：核查布局、`cpu_type`、`arm64_page_shift`、`container_en`、`has_libsylixos_a`、`libstdc++.so` emutls（`__emutls_v._ZSt11__once_call`）与 GCC 主版本、`symbol.{c,h,ld}` 一致性、`abi_hash` 与跨版本符号差集。
- `base deploy-list`：读取并筛选 `deploy-manifest.json`（`--platform` 与 `--arch` 互斥）；默认隐藏未映射项，传 `--include-unmapped` 一并展示，同时输出 `unmapped_warnings`。

### 板端运行态部署视图（`deploy/` + `deploy-manifest.json`）

`sycc base build` 默认为每个槽位产出 `<out>/deploy/<PLAT>/<Profile>/`（板端 1:1 根文件系统树）与 `<out>/deploy/<PLAT>/<Profile>/deploy-manifest.json`（由 `.sycc-abi.json` 的 `deploy_dir`/`deploy_manifest`/`deploy_manifest_sha256` 引用）：

- **只放已 strip 运行态文件**：优先收集各组件 `strip/` 下产物，未 strip 的 ELF 自动调用交叉 `strip`（`.ko` 使用 `--strip-unneeded`）；严禁收录 `.a`/`.o`/`.d`/`.h`/`.hpp`/`.c`/`.cpp`/`.mk`/`.sh`/`.map`/`.siz`/`.rsp`/`.json` 等构建/开发文件、`symbol.*`、`makesymbol.*`、`.sycc-*` 与历史遗留 `libstdcpp.so`。
- **三级映射优先级**（从高到低）：
  1. **`.sycc/config.toml` 覆写**（`mapping_source = "config"`）：命中 `[[base_build.deploy.rules]]` 按配置排除（`exclude = true`）或指定 `board_path`、`category`；
  2. **内置标准表 + 源 Base `.reproject` `<UploadPath>`**（`builtin` / `reproject`）：内置覆盖 `libvpmpdm.so`/`libstdc++.so`/`libcextern.so`、`*.ko`、内置命令、ECS 与 7 个中间件的标准板端路径；若源 Base 根目录或组件目录的 `.reproject` `<UploadPath>` 给出不同路径或补充映射，采用 `.reproject`；
  3. **自动兜底与 `unmapped` 告警**（`fallback` / `unmapped`）：未命中前两级时，`*.ko -> /lib/modules/<name>`、`*.so`/`*.so.* -> /lib/<name>`；其余未识别运行态文件不拷入 `deploy/` 树，记为 `unmapped = true`、`board_path = null` 并在 `unmapped_warnings` 告警，需在 `[[base_build.deploy.rules]]` 中显式声明。
- **板端同步方式**：
  - **直接同步**：在 Base 工程内运行 `sycc deploy --device <name|ip> [--component <name>] [--category <cat>] [--dest /tmp/...|--apply-system|--dry-run] [--verify size|sha256|none]`（全架构统一使用内置原生 FTP 原子部署；直接写板端系统路径需显式 `--apply-system`，详见下文「设备管理与产物部署」）。
  - **清单定制同步**：需自定义筛选或外部脚本增量推送时，运行 `sycc base deploy-list <base> --platform <PLAT> [--component ...] [--category ...] --json` 导出 `deploy_root`、`local_path`、`board_path`、`sha256`、`size` 供外部分发使用。

### 内核静态库（klib）与 BSP

```bash
sycc klib build [source_dir] [--base <base>] [--arch|--platform <plat>] [--profile <name>] \
  [--name <name>] [--kind source|prebuilt-unpack] [--out-dir <dir>] [-j|--jobs N] \
  [--make-var K=V...] [--no-ccache] [--no-reproducible-prefix-map] [--clean] [--verbose] [--json]

sycc bsp build [source_dir] [--base <base>] [--board <board>] [--arch|--platform <plat>] [--profile <name>] \
  [--out-dir <dir>] [--klib <name=path|manifest>...] [-j|--jobs N] [--make-var K=V...] \
  [--no-ccache] [--no-reproducible-prefix-map] [--skip-verify] [--clean] [--verbose] [--json]

sycc bsp verify [out_dir] [--manifest <path>] [--base <base>] [--arch|--platform <plat>] [--profile <name>] \
  [--expected-entry <hex>] [--require-dtb] [--require-boot-image] [--strict] [--json]
```

- `klib build`：只读读取 Base `.sycc-abi.json`；`source` 在隔离 staging 中用 `BasePassthrough` 构建，`prebuilt-unpack` 在输出槽位 out-of-tree 解包预编 `.a` 为 `.o`，写入 `.sycc-klib.json`（含 `base_abi_hash`）。
- `bsp build`：强校验 Base `libsylixos.a`、`symbol.{c,h}` 及每个 klib 的 `base_abi_hash == base.abi_hash`（不匹配即失败退出），屏蔽 `WORKSPACE_*`，两步防竞态执行 Make（先单线程预生成 `config.h`/`bspVersion.h`/`symbol.c`，再并行 `all`），执行可选 `[bsp.post_build]` 并写入 `.sycc-bsp.json`，默认自动执行 `bsp verify`（`--skip-verify` 跳过）。
- `bsp verify`：离线校验 `.sycc-bsp.json` 制品 SHA256、Base 与 klib `abi_hash`、`ET_EXEC` 架构/入口/段、DTB 魔数 `0xd00dfeed` 及可选 boot image。

### 工程脚手架、初始化与迁移

```bash
sycc create <name> [--lang cpp|c] [--kind app|lib|ko|mixed|base|klib|bsp] \
  [--platform <plat>...] [--compiler gcc|clang] [--install-prefix <path>] [--base <alias>] [--dir <path>] [--force]
sycc init [--name <name>] [--kind app|lib|ko|mixed|base|klib|bsp] \
  [--build-system cmake|autotools|make|gyp|custom] [--platform <plat>...] [--compiler gcc|clang] \
  [--install-prefix <path>] [--base <alias>] [--force] [--no-migrate] [--remove-legacy]
sycc migrate [--dir <path>] [--force] [--remove-legacy] [--json]
```

- `create` 生成开箱即编的最小工程（`CMakeLists.txt`、`src/`、`.sycc/` 与 `.gitignore`），`app` 默认 `install_prefix = "/apps/<slug>"`、`ko` 默认 `"/lib/modules"` 且 `strip = false`、`lib` 默认 `"/usr/local"`，`[[armory]]` 省略 `include` 时自动复用 `[build].install_prefix`；仅在显式传 `--compiler` 时写入 `[build].compiler`（`base`/`klib`/`bsp` 拒绝 `--compiler clang`）。
- `init` 在当前目录生成 `.sycc/{.gitignore,config.toml,SYLIXOS.md}`（`app`/`lib`/`ko`/`mixed` 同时生成 `ARMORY_README.md`；`base`/`klib`/`bsp` 不生成），`--platform`（别名 `--arch`）支持重复传参或逗号分隔，`--compiler` 行为同 `create`；检测到 `.rlproject/`、`.armoryrc.json` 或 `armory.json`（且 `--kind` 非 `base`/`klib`/`bsp`）时自动执行迁移并叠加 CLI 覆写参数，解析 `CMakeLists.txt` 的 `install(TARGETS/FILES ... DESTINATION ...)` 推断精确 `[[armory]].include`；传 `--no-migrate` 跳过自动迁移，`--remove-legacy` 迁移后清理旧元数据。
- `migrate` 从 `.rlproject/` 与 `.armoryrc.json` / `armory.json` 迁移至 `.sycc/`，默认保留旧文件；构建与校验通过后再按需传 `--remove-legacy` 清理。

### 设备管理与产物部署

```bash
sycc device add <name> <host> [--platform <plat>] [--ftp-port N] [--ftp-user <u>] [--ftp-password <p>] \
  [--dest <path>] [--default]
sycc device list [--json]
sycc device rm <name>
sycc deploy [-d|--device <name|ip>] [--platform <plat>] [--base <base>] [--profile <name>] [--out-dir <dir>] \
  [--dest <board_dir>] [--ftp-port N] [--ftp-user <u>] [--ftp-password <p>] \
  [--verify size|sha256|none] [--component <name>] [--category <cat>] \
  [--apply-system] [--dry-run] [--json]
```

- `device list --json` 自动将已保存的 `ftp_password` 脱敏为 `"<redacted>"`，不输出明文密码。
- `deploy` 全架构统一使用内置原生被动模式 FTP（零外部依赖，与 `sydb` 零互相依赖），按 `[deploy].files > [deploy].include > install_dir` 1:1 上传（指定 `--dest` 时自动剥离 `install_prefix` 前缀重定位），打印本次部署的 profile 并在存在更新的其他 profile 产物时告警；亦可通过 `sycc build --deploy [<device>] [--deploy-dest <board_dir>] [--deploy-verify size|sha256|none] [--deploy-dry-run]` 构建后联动部署。
- **传输、原子替换与校验机制**：
  - FTP 连接参数优先级：`CLI（--ftp-port/--ftp-user/--ftp-password）> 环境变量（SYCC_FTP_PORT/SYCC_FTP_USER/SYCC_FTP_PASSWORD）> device 配置 > 默认 21/root/root`。
  - 单文件采用同目录临时文件 `STOR` -> 完整性校验（`--verify` 默认 `size` 核对字节数拦截断流假 `226`，`sha256` 流式 `RETR` 回读比对 SHA-256，`none` 跳过）-> `SITE CHMOD` 同步文件权限 -> `RNFR`/`RNTO` 原子替换（支持安全覆盖正在运行的 ELF，失败自动 `DELE` 清理临时文件且保留原文件）；整批完成后发一次 `SITE SYNC` 落盘（服务端不支持返回 `500` 时仅记录 warning 不阻断）。
  - `--json` 输出保留 `"transport": "ftp"` 并包含 `"verify": "size"|"sha256"|"none"`。
- **安全护栏与职责边界**：`base` 写系统路径需显式 `--apply-system`（或 `--dest /tmp/...` / `--dry-run`），`bsp` 需显式 `--dest`，`klib` 拒绝上板部署；静态拒绝 `/` 根文件、`/dev`/`/proc`/`/sys`、`-` 开头路径段与超 512 字节路径，并在上传前通过 `CWD /<top>` 与 `NLST /` 预检板端顶层目录（绝不自动 `MKD /<top>` 污染内存 `rootFs`，安装树含 `share/man` 等路径时配置 `[deploy].include`/`exclude`）。板端运行命令、`.ko` 模块加载（`modulereg`）、日志/探针、调试与串口操作归 `sylixos` 技能（`sydb` / Telnet）。

### 多 Profile 构建、环境与静态分析导出

```bash
sycc build [profile 选项] [--all-targets] [--cmake-bin <path>] [--policy-min <ver>] [-j N] [-D K=V...] \
  [--target <t>...] [--clean-config] [--no-install] [--strip|--no-strip] [--verbose] \
  [--deploy [<device>]] [--deploy-dest <board_dir>] [--deploy-verify size|sha256|none] [--deploy-dry-run]
sycc clean [--platform|--arch <plat>...] [--profile <name>] [--out-dir <dir>] \
  [--build] [--install] [--profiles] [--dist] [--staging] [--all] [--dry-run] [--json]
sycc env [profile 选项] [--shell|--explain|--json|--clang-args [--cxx|--c] [--format extra-args|args|clangd|json]]
sycc compile-db [profile 选项] [--input <path>] [--output <path>] [--in-place] [--json]
sycc cmake [profile 选项] [--cmake-bin <path>] [--policy-min <ver>] [--build-dir <dir>] [-- <cmake 参数>...]
sycc run [profile 选项] -- <命令>...
```

- `build` 按 `[project].kind`（`base`/`klib`/`bsp`）与 `build_system`（`cmake`/`make`/`autotools`/`custom`）统一分发，支持 `--platform`（`--arch` 别名）与 `--all-targets`（遍历 `targets.supported`，未配置时回退 `targets.default`）；`--deploy` 与 `--all-targets`/`--no-install` 互斥。`base`/`klib`/`bsp` 工程自动忽略全局 `compiler`/`linker`/`toolchain_order` 固定走原版 ACOINFO GCC + GNU `ld`，显式传入 `--compiler clang`、`--linker lld|mold`、`--toolchain` 或对应环境变量/工程配置时直接报错。CMake 路径单进程完成 profile 物化、SHA256 配置指纹（`.sycc-config.sha256` / `.sycc-toolchain.sha256`，含 `compiler`/`linker`/真实 `gcc`、`real_clang`、`real_lld`、`real_mold`、`llvm_gold_plugin` 规范路径与 GCC 版本，切换编译器、链接器或工具链槽位自动清理过期构建目录并重配）跳过/增量 configure、Ninja/CMake 构建与基于 `.sycc-install.stamp` 的按需安装和 strip（`ko` 模式自动禁用 `--strip`）。
- `clean` 离线清理构建产物、安装目录、物化 profile 缓存、Armory `dist` 及本工程对应的 `base`/`klib`/`bsp` staging 目录（无需 Base SDK 或工具链）。无参数或 `--all` 全量清理（`--all` 与筛选/作用域选项互斥）；仅传 `--platform`/`--profile` 时默认清理匹配槽位的 `build`/`install`/`profiles`/`staging` 并保留 `dist`；严格保护源码目录、`.sycc/config.toml`、`.sycc/deps` 及共享缓存（`cache/deps`、`cache/ccache`），`--dry-run` 仅预览不删除。
- `env`：`--shell` 输出可直接 `eval` 的 `env.sh`（含 `SYCC_COMPILER`/`SYCC_LINKER`/`SYCC_TOOLCHAIN_SOURCE`）；`--explain` 打印生效工具链槽位、GCC 版本、`origin`、回退来源、Base `libstdc++` GCC 主版本、头/库目录、`scoped` 依赖变量与符号 rsp 展开结果（Clang 与 `mold` 模式下同时展示 `Real Mold:`、`LLVMgold plugin:`、`Mold ld-shim:`、`crtend0.o:`、target triple、真实 Clang/LD/LLD 与 CRT startfiles/endfiles）；`--clang-args` 导出目标架构的 Clang 兼容编译参数（默认 C++，`--c` 切 C；默认 `extra-args`，`--json` 时默认 `json`），自动过滤 GCC 专有标志，可用于 `clang-tidy` 或生成 `.clangd`（`--format clangd`）。
- `compile-db` 展开 `compile_commands.json`（默认当前 profile 的 `<build_dir>/compile_commands.json`，未传 `--output` 或传 `--in-place` 时原地原子写回，幂等且跳过已展开条目与汇编文件），把 GCC/Clang wrapper 隐藏的 `--target`/`-DSYLIXOS`/ABI 标志/头路径写入条目并过滤 Clang 不兼容标志。
- `cmake` 配置阶段自动注入自包含 `toolchain.cmake`（继承 `--compiler`/`--linker`/`--toolchain`，Clang 模式加载内置 `Platform/SyccSylixOS-Clang*.cmake`）、`CMAKE_BUILD_TYPE` 及当前 profile 的 `cmake_defines`/`cmake_args`；传入 `--build` / `--install` 时直接透传（目标根前缀自动补 `DESTDIR`）。CMake 4.x 下旧上游工程可传 `--policy-min 3.5`。
- `make`/`autotools`/`custom` 构建与 `sycc run` 统一在隔离交叉环境下执行：导出带目标前缀的 `CC/CXX/AR/RANLIB/NM/STRIP`（Clang 模式 `CC`/`CXX` 指向 `<prefix>clang`/`<prefix>clang++`）、`PKG_CONFIG_LIBDIR`、`SYCC_*`/`SYCC_DEP_*` 并清除 `PKG_CONFIG_PATH`，同时保留宿主 `BUILD_CC`/`CC_FOR_BUILD` 与 `BUILD_CXX`/`CXX_FOR_BUILD`；前置到 `PATH` 的 `bin_dir` 仅含带前缀工具名，不遮蔽宿主 `cc`/`gcc`。

### 第三方只读依赖

```bash
sycc dep fetch <@scope/pkg[@ver]> --arch <plat> [--repo <alias>] [--cache-dir <dir>] \
  [--include-subdir <dir>...] [--exclude-include-subdir <dir>...] [--alias <name>]
sycc dep inspect <dir> [--base <base>] [--arch <plat>] [--profile <name>] [--json]
```

- `dep fetch` 经 `armory get` 拉取 `-devel` 包至只读缓存（`<cache>/deps/<pkg>@<ver>/`），stdout 输出可直接传给 `--dep-prefix` 的目录路径：
  - `SylixOS/noarch` 多架构包在 `_noarch_raw/` 共享原料缓存，跨平台投影不重复下载；自动识别标准前缀、`*/install-sylixos/<PLAT>/` 与 RealEvo 工程快照三类布局按平台投影，并重定位 `.pc` 路径（缺失 `prefix=` 时自动补齐）。
  - 版本支持精确号、SemVer 范围（如 `^1.1.0`、`~1.1`、`>=1.0.0 <2.0.0`）与 `latest`（省略 `@ver` 默认 `latest`），默认优先命中本地已就绪缓存支持离线解析；设 `SYCC_REFRESH_DEPS=1` 强制联网刷新远端版本与 `latest` 缓存。
  - `--include-subdir` / `--exclude-include-subdir` 按过滤哈希隔离投影目录，裁剪无关头文件。
- `dep inspect` 检查依赖前缀中的 include/lib/pkgconfig/cmake 布局及是否遮蔽 Base 系统 `.so`。

### 离线 ELF/ABI 校验

```bash
sycc verify [targets...] [--base <base>] [--arch <plat>] [--profile <name>] \
  [--dep-prefix <dir|alias>...] [--allow-ko <ko>...] [--compare-base <base>...] \
  [--kind auto|app|so|ko] [--x18 warn|fail|off] [--base-self-check] [--fast] [--strict] [--json]
```

- 省略 `targets` 时自动读取 `.sycc/config.toml` 的 `[verify].targets`。
- `--compare-base` 对照多套 Base 检查跨版本符号兼容；`--base-self-check` 仅用于 Base 系统库自检（精确规则见 [abi-and-troubleshooting.md](abi-and-troubleshooting.md)）；`--fast` 跳过耗时的指令级扫描；`--strict` 将所有 `WARN` 升级为 `FAIL`。

### Armory 打包与发布

```bash
sycc package [--platform <plat>...] [--base <base>] [--profile <name>] [--dep-prefix <dir|alias>...] \
  [--out-dir <dir>] [--package <name>...] [--version <ver>] [--skip-verify] [--allow-build-meta] [--json]
sycc publish [armory.json|dir] [--platform <plat>...] [--base <base>] [--profile <name>] [--package <name>...] \
  [--version <ver>] [--out-dir <dir>] [--skip-verify] [--allow-build-meta] [--repo <alias>] \
  [--access public|visible|private] [--dry-run] [--force] [--tag <tag>...] [--no-verify-info] [--json]
```

- `package` 按 `[[armory]].profile`（CLI `--profile` 可临时覆盖）定位对应命名 profile 的 `install_dir` 与依赖闭包（含 `scoped` 依赖），未显式填写 `include`/`files` 且 `install_prefix != "/"` 时自动沿用 `[build].install_prefix`；按可复现 USTAR `.tar.gz` 打包（支持 `SOURCE_DATE_EPOCH`），保留原构建目录未剥离符号的 ELF 供 GDB 使用，默认执行 strip 前/后与沙箱解压后三级校验并输出 `armory.json`、`README.md` 与 `SHA256SUMS`。
- `publish` 省略路径参数时自动先执行 `package` 再发布；要求 `armory >= 2.2.0`，强制先执行 `armory publish --dry-run --json --no-input` 预检，默认拒绝覆盖已有版本，发布后默认回查远端 `armory info`（`--no-verify-info` 跳过）。实际发布须先获授权。

## 诊断与环境变量排错

| 环境变量 | 作用与使用场景 |
| --- | --- |
| `SYCC_TRACE=1` | wrapper 向 stderr 打印 `[sycc-trace] mode=... cmd=...`，核对重写后的真实工具链路径与编译/链接参数 |
| `SYCC_TARGET_KIND=app\|so\|ko\|raw` | 强制覆盖链接模式识别（`so` 同 `shared`，`ko` 同 `kernel`）；`raw` 完全透传原参数不做改写，用于非标准脚本误判或特殊探测 |
| `SYCC_ALLOW_ANON_VERSION_SCRIPT=1` | 仅在确认上游 `--version-script` 为纯匿名本地符号隐藏脚本（无 GNU 符号版本节点）时放行 |
| `SYCC_REFRESH_DEPS=1` | 强制联网查询远端刷新 SemVer 范围与 `latest` 依赖缓存（默认优先本地缓存离线解析） |
| `SYCC_NO_CCACHE=1` | 单次禁用 wrapper 内置 `ccache` |
| `SYCC_QUIET_CCACHE_WARN=1` | 静默检测到外层 `CCACHE_DISABLE=1` 时的告警（优先移除外层 `CMAKE_*_COMPILER_LAUNCHER=ccache`） |
| `SYCC_COMPILER` / `SYCC_LINKER` / `SYCC_CLANG_BIN` | 覆盖编译器后端（`gcc\|clang`）、链接器后端（`auto\|gnu\|lld\|mold`）与宿主机 `clang` 二进制路径（`base`/`klib`/`bsp` 显式设 `SYCC_COMPILER=clang` 或 `SYCC_LINKER=lld\|mold` 直接报错） |
| `SYCC_MOLD_BIN` / `SYLIXOS_MOLD` | 指定真实 `mold` 可执行文件路径（优先级高于 `mold_bin` 与默认路径发现） |
| `SYCC_MOLD_NO_FALLBACK=1` | 禁用 GCC `ld-shim` 对 `-r -flto` 与 32 位仿真的自动回退 `ld.bfd` |
| `SYCC_NO_APP_VERSION_SCRIPT=1` | 禁用 `ld.lld`/`mold` 用户态 App 自动注入的匿名导出表 |
| `SYCC_NO_THINLTO_CACHE=1` | 禁用 `ld.lld`/`mold` Clang ThinLTO 自动挂载的 `--thinlto-cache-dir` / `-plugin-opt=cache-dir` |
| `SYCC_NO_LINK_SYMCHECK=1` | 临时禁用 `ld.lld`/`mold` 链接后的 `verify-index.json` 强未定义符号校验 |
| `SYCC_TOOLCHAIN` | 指定本机配置中的逻辑工具链槽位名（如 `acoinfo` 或自定义 RealEvo 槽位，禁止路径分隔符与绝对路径；缺失目标架构时直接报错不回退；`base`/`klib`/`bsp` 显式设置直接报错） |
| `SYCC_BASE` / `SYCC_DEVICE` / `SYCC_CONFIG` / `SYCC_COMPILER_ROOT` | 覆盖默认 Base、默认部署设备、本机配置文件路径与交叉工具链根目录（`SYCC_COMPILER_ROOT` 支持 `:` 分隔多路径） |
| `SYCC_FTP_PORT` / `SYCC_FTP_USER` / `SYCC_FTP_PASSWORD` | 覆盖 FTP 端口与凭据（优先级低于 CLI 参数、高于设备配置与默认 `21/root/root`） |
| `XDG_CACHE_HOME` | 控制 `sycc` 缓存根目录（含依赖缓存与存量 Base 只读探针缓存 `$XDG_CACHE_HOME/sycc/inferred-abi/`，默认 `~/.cache/sycc/`） |
