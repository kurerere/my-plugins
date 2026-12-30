# sycc 配置、子命令关键行为与排错

## 本机配置（`~/.config/sycc/config.toml`）

```toml
default_base = "lts365"
default_device = "pi5"
compiler_root = "/opt/acoinfo/realevo-stream/compiler"
ccache = "auto"
compiler = "gcc"               # gcc（默认）| clang
linker = "auto"                # auto（默认）| gnu | lld | mold
toolchain = "acoinfo"          # 逻辑工具链槽位名
clang_bin = "/usr/bin/clang"   # 可选；省略时按 SYCC_CLANG_BIN > PATH 发现
clangxx_bin = "/usr/bin/clang++"
lld_bin = "/usr/bin/ld.lld"
mold_bin = "/home/user/.local/bin/mold" # 可选；省略时按 SYCC_MOLD_BIN > ~/.local/bin/mold > PATH 发现

[profiles.dev]
compiler = "clang"
linker = "lld"
toolchain = "acoinfo"

[toolchains.realevo-alt]
root = "/path/to/another-realevo/compiler"

[bases]
lts365 = "/path/to/base-lts365"

[devices.pi5]
host = "10.12.8.189"
platform = "ARM64_GENERIC"

[dep_prefixes.vsoa]
ARM64_GENERIC = "/path/to/vsoa-arm64"
X86_64 = "/path/to/vsoa-x86_64"
```

- `acoinfo` 为内置保留槽位名（官方 ACOINFO GCC）；未显式指定 `--toolchain` 时按 `toolchain_order` 顺序解析，目标架构缺失或槽位残缺自动回退至 `acoinfo`，显式指定且缺失时直接报错不降级。
- `sycc base register` 与 `sycc device add/rm` 原子写回本机配置，不产生 `.bak`。

## 工程配置（`.sycc/config.toml`）

`[project].kind` 支持 `app | lib | ko | mixed | base | klib | bsp`。除板端 `board_path` 外均禁止写宿主机绝对路径。

### 应用 / 共享库 / 内核模块

```toml
[project]
name = "demo-app"
version = "1.0.0"
kind = "app"
build_system = "cmake"         # cmake | autotools | make | gyp | custom
base = "lts365"

[build]
default_profile = "dev"
out_dir = ".sycc/out"
install_prefix = "/apps/demo-app"
strip = false
compiler = "gcc"
linker = "auto"
toolchain = "acoinfo"          # 仅逻辑槽位名

[deploy]
exclude = ["*.debug"]          # 可选 dest / include / files = [{ src, dst, mode }]

[deps]
prefixes = ["libarchive"]
scoped_prefixes = { boringssl = "third_party/boringssl" }

[[deps.armory_devel]]
name = "@sylixos-middleware/openssl-devel"
version = "^1.1.1"             # 精确号、SemVer 范围或 "latest"
alias = "openssl"
scope = "scoped"               # "global"（默认）| "scoped"
include_subdirs = ["openssl"]
exclude_include_subdirs = ["crypto", "internal"]

[profiles.dev]
base_profile = "release"
cmake_build_type = "Release"

[profiles.test]
inherits = "dev"
build_dir = "build-test"
install_dir = "install-test"
[profiles.test.cmake_defines]
ENABLE_TESTS = "ON"
[profiles.test.deps]
prefixes = ["gtest"]

[[armory]]
name = "@cloudnative/demo-app"
kind = "runtime"
profile = "dev"
include = ["apps/demo/demo-app"]
```

- `inherits` 链按父到子合并（检测循环继承）；命名 profile 可覆写 `compiler`/`linker`/`toolchain`/`cmake_args`/`cflags`/`cxxflags`/`ldflags`/`env`。
- `scoped` 依赖导出 `SYCC_DEP_<ALIAS>_{ROOT,INCLUDE_DIR,LIB_DIR}`（`<ALIAS>` 取 `alias` 或包名去 `@scope/` 与 `-devel` 后转大写下划线）。
- 仅用内置 `release|debug` 时产物位于 `.sycc/out/{build,install}/<profile>/`。

### Base（`kind = "base"`）

```toml
[project]
name = "sylixos-base-64k"
version = "3.6.5"
kind = "base"
build_system = "make"

[base_build]
source_dir = "."
out_dir = ".sycc/out/base"
page_shift = 16                # 12 | 14 | 16
container_en = true            # true 时同步启用 LW_CFG_OVERLAYFS_EN
with_middlewares = ["zlib", "openssl"] # 可选：zlib/libreadline/openssl/libarchive/libsqlite3/libcurl/openssh（按 DAG 解析）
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

- `[[base_build.deploy.rules]]`：`source` 或 `pattern` 必填其一；`exclude = true` 时排除，否则 `board_path` 必填且须以 `/` 开头无 `..`（支持 `{name}` 或以 `/` 结尾自动拼文件名）；`category` 取 `syslib|kernel-module|builtin-app|ecs|middleware|config`。

### klib（`kind = "klib"`）

```toml
[project]
name = "liblicense-sdk"
version = "1.0.0"
kind = "klib"
build_system = "make"
base = "ecs390"

[klib]
name = "license_sdk"
kind = "prebuilt-unpack"       # source（隔离 staging 源码编译）| prebuilt-unpack（out-of-tree 解包预编 .a 为 .o）
source_dir = "."
out_dir = ".sycc/out/klib"
include_dirs = ["sdk"]
archive_globs = ["*.a"]
```

### BSP（`kind = "bsp"`）

```toml
[project]
name = "bsp-xs2"
version = "1.0.0"
kind = "bsp"
build_system = "make"
base = "lts365-64k"

[bsp]
board = "XSpirit2"             # 省略时从 Makefile/config.mk/唯一 SylixOS/bsp/<board> 推断
source_dir = "SylixOS"
out_dir = ".sycc/out/bsp"
reproducible_prefix_map = true # -fmacro-prefix-map 映射为 /sycc-bsp/<board>、/sycc-base、/sycc-klib/<name>

[bsp.klibs]
compat = "deps/compat"         # dep_prefixes 别名或相对目录/.sycc-klib.json，注入 SYCC_KLIB_<NAME>_DIR

[bsp.post_build]
command = ["python3", "SylixOS/tools/make-boot-image.py", "{bin}", "{dtb}", "{out_dir}/bspXSpirit2-boot.bin"]
[bsp.post_build.env]
TARGET_BOARD = "{board}"
```

- `bsp.post_build` 支持 7 个占位符：`{elf}`、`{bin}`、`{dtb}`（引用但未产出时报错）、`{out_dir}`、`{board}`、`{platform}`、`{profile}`（小写）。

## 子命令关键行为与边界

具体选项直接查 `sycc <子命令> --help`。以下仅列非显性行为：

- **`doctor` / `targets`**：`doctor` 区分商业版与非商业版 `cc1`（无商业版时无 SHM 降级为 `INFO`），并在配置 `toolchain_order` 时核验原版 ACOINFO GCC；`targets --all` 展开全部 64 条平台与 Armory 映射。
- **`base build` / `unpack` / `inspect` / `diff` / `deploy-list`**：
  - `base build` 在隔离 staging 只读消费源 Base（自动归一化 CRLF 与修补上游脚本），默认跑 `--base-self-check` 并生成运行态部署视图（`--skip-deploy` 跳过）；`--set-default` 需配 `--register` 或 `base_build.register_alias`。
  - `base unpack` 拦截路径穿越，默认将 `.mk`/`.sh` 的 CRLF 归一化为 LF。
  - **部署视图与 `deploy-list`**：`<out>/deploy/<PLAT>/<Profile>/` 只收已 strip 运行态文件（禁 `.a`/`.o`/`.h`/`.c`/`.mk`/`.sh`/`.map`/`symbol.*`/`.sycc-*`/`libstdcpp.so`）。映射优先级：`[[base_build.deploy.rules]]` > 内置标准表 + `.reproject` `<UploadPath>` > 自动兜底（`*.ko -> /lib/modules/`、`*.so* -> /lib/`）；其余未识别文件不拷入并在 `unmapped_warnings` 告警（`--include-unmapped` 可查看）。
- **`klib build` / `bsp build` / `bsp verify`**：`bsp build` 屏蔽 `WORKSPACE_*`，强校验 Base 与 klib `abi_hash` 一致，两步防竞态 Make（先 `-j1` 生成 `config.h`/`bspVersion.h`/`symbol.c`，再并行 `all`），默认自动跑 `bsp verify`（校验 `ET_EXEC`、入口、DTB 魔数 `0xd00dfeed` 及 SHA256）。
- **`create` / `init` / `migrate`**：`create` 与 `init` 仅在显式传 `--compiler` 时写入 `[build].compiler`；`init` 检测到 `.rlproject/`/`.armoryrc.json`/`armory.json`（且非内核工程）时自动迁移并叠加 CLI 覆写，`migrate` 默认保留旧文件（校验通过后按需 `--remove-legacy`）。
- **`device` / `deploy`**：
  - `device list --json` 自动将 `ftp_password` 脱敏为 `"<redacted>"`。
  - `deploy` 凭据优先级 `CLI > SYCC_FTP_* > device 配置 > 21/root/root`。单文件采用临时文件 `STOR` -> 校验（默认 `size`，`sha256` 回读比对，`none` 跳过）-> `SITE CHMOD` -> `RNFR`/`RNTO` 原子替换（可安全覆盖运行中 ELF），整批后发 `SITE SYNC`（返回 `500` 仅 warn）。
  - 静态拒绝 `/`、`/dev`/`/proc`/`/sys`、`-` 开头路径段及超 512 字节路径，上传前预检板端顶层目录（不自动 `MKD /<top>` 污染内存 `rootFs`；安装树含 `share/man` 等非标准顶层时用 `[deploy].include`/`exclude` 过滤）。
- **`build` / `clean`**：`build --deploy` 与 `--all-targets`/`--no-install` 互斥；切换编译器、链接器或工具链自动清理旧 CMake 缓存。`clean` 离线执行，仅传 `--platform`/`--profile` 时默认保留 `dist`，始终保护源码、`.sycc/config.toml`、`.sycc/deps` 与共享缓存。
- **`env` / `compile-db` / `cmake` / `run`**：`env --explain` 输出生效槽位、回退来源、Base `libstdc++` 主版本与 `mold`/`LLVMgold`/`crtend0.o` 路径；`env --clang-args --format clangd` 可生成 `.clangd`。`compile-db` 默认原地原子展开（幂等，跳过汇编）。CMake 4.x 下旧工程传 `--policy-min 3.5`。
- **`dep fetch`**：`SylixOS/noarch` 包在 `_noarch_raw/` 共享原料缓存，跨平台投影不重复下载；重定位 `.pc` 路径（缺 `prefix=` 自动补齐）；`--include-subdir`/`--exclude-include-subdir` 按过滤哈希隔离投影。
- **`verify`**：省略 `targets` 时读 `[verify].targets`；`--compare-base` 核对多 Base 兼容；`--fast` 跳过指令级扫描；`--strict` 将 `WARN` 升级为 `FAIL`。
- **`package` / `publish`**：`package` 按 `[[armory]].profile` 取产物与 `global`+`scoped` 依赖闭包，打可复现 USTAR `.tar.gz` 并做 strip 前/后/沙箱解压后三级校验。`publish` 要求 `armory >= 2.2.0`，先执行 `--dry-run --json --no-input` 预检，发布后默认回查 `armory info`（`--no-verify-info` 跳过）。

## 诊断与环境变量

| 环境变量 | 作用 |
| --- | --- |
| `SYCC_TRACE=1` | wrapper 向 stderr 打印 `[sycc-trace]`，核对真实工具链与重写后参数 |
| `SYCC_TARGET_KIND=app\|so\|ko\|raw` | 强制链接模式；`raw` 原样透传用于非标准探测 |
| `SYCC_ALLOW_ANON_VERSION_SCRIPT=1` | 仅在确认为纯匿名本地隐藏脚本（无 GNU 符号版本节点）时放行 |
| `SYCC_REFRESH_DEPS=1` | 强制联网刷新 SemVer 范围与 `latest` 依赖缓存 |
| `SYCC_NO_CCACHE=1` / `SYCC_QUIET_CCACHE_WARN=1` | 单次禁用内置 `ccache` / 静默外层 `CCACHE_DISABLE=1` 告警 |
| `SYCC_COMPILER` / `SYCC_LINKER` / `SYCC_TOOLCHAIN` | 覆写编译器、链接器与逻辑工具链槽位（内核工程显式设非默认报错） |
| `SYCC_CLANG_BIN` / `SYCC_MOLD_BIN` | 指定 `clang` / `mold` 路径 |
| `SYCC_MOLD_NO_FALLBACK=1` | 禁用 GCC `ld-shim` 对 `-r -flto` 与 32 位仿真的 `ld.bfd` 回退 |
| `SYCC_NO_APP_VERSION_SCRIPT=1` | 禁用 `ld.lld`/`mold` App 自动匿名导出表 |
| `SYCC_NO_THINLTO_CACHE=1` | 禁用 `ld.lld`/`mold` ThinLTO 缓存挂载 |
| `SYCC_NO_LINK_SYMCHECK=1` | 临时关闭 `ld.lld`/`mold` 链接后强未定义符号校验 |
| `SYCC_BASE` / `SYCC_DEVICE` / `SYCC_CONFIG` / `SYCC_COMPILER_ROOT` | 覆写默认 Base、设备、本机配置与工具链根目录（多路径 `:` 分隔） |
| `SYCC_FTP_PORT` / `SYCC_FTP_USER` / `SYCC_FTP_PASSWORD` | 覆写 FTP 连接参数（高于 device 配置、低于 CLI） |
| `XDG_CACHE_HOME` | 控制缓存根目录（含存量 Base 推断缓存 `$XDG_CACHE_HOME/sycc/inferred-abi/`） |
