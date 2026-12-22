# sycc 配置、子命令与排错

## 本机与工程配置示例

本机配置 `~/.config/sycc/config.toml` 集中管理 `default_base`、`compiler_root`、`extra_compiler_roots`、`cache_dir`、`ccache`、`armory_bin`、`[bases]` 别名与 `[dep_prefixes.<alias>]` 架构路径映射，避免在代码仓写死宿主机路径：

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

工程配置 `.sycc/config.toml` 核心片段（命名多 Profile、分层依赖与打包 Profile 绑定）：

```toml
[build]
default_profile = "dev"
out_dir = ".sycc/out"
strip = false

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
[profiles.prod.cmake_defines]
USE_LTO = "ON"

[[armory]]
name = "@cloudnative/demo-app"
kind = "runtime"
profile = "prod"             # 显式绑定打包与校验所用的命名 profile
include = ["apps/demo/demo-app"]
```

- 命名 profile 还支持 `cmake_args`、`cflags`/`cxxflags`/`ldflags` 与 `env`；`inherits` 链按父到子合并（检测循环继承）。
- `scoped` 依赖导出变量名为 `SYCC_DEP_<ALIAS>_{ROOT,INCLUDE_DIR,LIB_DIR}`（`<ALIAS>` 取 `alias` 或包名去 `@scope/` 与 `-devel` 后转大写下划线）。
- 未定义命名 profile 且仅用内置 `release|debug` 时，产物位于 `.sycc/out/{build,install}/<profile_name>/`。

## 核心子命令

构建与环境类命令（`build`、`env`、`compile-db`、`cmake`、`run`）共用 profile 选项：`--arch <plat>`、`--base <base>`、`--profile <name>`（内置 `release|debug` 或命名 `[profiles.<name>]`）、`--mode user|ko`、`--dep-prefix <dir|alias>`（可重复）、`--allow-ko <ko>`（可重复）、`--out-dir <dir>`、`--no-ccache`。

### 环境检查与 Base 对比

```bash
sycc doctor [--json]
sycc targets [--all] [--json]
sycc base inspect <base> [--arch <plat>] [--profile <name>] [--json]
sycc base diff <base-a> <base-b> [--arch <plat>] [--profile <name>] [--json]
```

- `doctor` 检查 13 套交叉工具链、`armory`、`ccache`、CMake 版本与系统目录 `SylixOS*.cmake` 补丁残留、`strace`、`sydb`。
- `targets` 默认列出各架构代表平台（`ARM64_GENERIC` 与 `X86_64` 为一等平台），`--all` 展开全部 64 条标准平台及 Armory 架构名映射。
- `base inspect` / `base diff` 核查 Base 健康度、导出符号数量以及跨版本（如 LTS 3.6.5 与 ECS 3.9.0）内核与系统库符号差集。

### 工程初始化与迁移

```bash
sycc init [--name <name>] [--kind app|lib|ko|mixed] [--build-system cmake|autotools|make|gyp|custom] [--arch <plat>...] [--force]
sycc migrate [--dir <path>] [--force] [--remove-legacy] [--json]
```

- `init` 在当前目录生成 `.sycc/{config.toml,SYLIXOS.md,ARMORY_README.md}` 骨架，`--arch` 可重复传入多个平台。
- `migrate` 从 `.rlproject/` 与 `.armoryrc.json` / `armory.json` 迁移至 `.sycc/`，默认保留旧文件；构建与校验通过后再按需传 `--remove-legacy` 清理。

### 多 Profile 构建、环境与静态分析导出

```bash
sycc build [profile 选项] [--cmake-bin <path>] [--policy-min <ver>] [-j N] [-D K=V...] \
  [--target <t>...] [--clean-config] [--no-install] [--strip|--no-strip] [--verbose]
sycc env [profile 选项] [--shell|--explain|--json|--clang-args [--cxx|--c] [--format extra-args|args|clangd|json]]
sycc compile-db [profile 选项] [--input <path>] [--output <path>] [--in-place] [--json]
sycc cmake [profile 选项] [--cmake-bin <path>] [--policy-min <ver>] [--build-dir <dir>] [-- <cmake 参数>...]
sycc run [profile 选项] -- <命令>...
```

- `build` 单进程完成 profile 物化、SHA256 配置指纹（`.sycc-config.sha256`）跳过/增量 configure、Ninja/CMake 构建（有 `build.ninja` 且本机存在 `ninja` 时直调 `ninja -C`）与基于 `.sycc-install.stamp` 的按需安装和 strip（安装前缀为目标根路径且未设 `DESTDIR` 时自动重定向至 `install_dir`），在命名多 profile 间零重编切换；`--clean-config` 清理当前 profile 的 `build_dir` 与 stamp 强制重新配置。
- `env`：`--shell` 输出可直接 `eval` 的 `env.sh`；`--explain` 打印工具链、头/库目录、`scoped` 依赖变量与符号 rsp 展开结果；`--clang-args` 导出目标架构的 Clang 兼容编译参数（默认 C++，`--c` 切 C；默认 `extra-args`，`--json` 时默认 `json`），自动过滤 GCC 专有标志，可直接用于 `clang-tidy` 或生成 `.clangd`（`--format clangd`）。
- `compile-db` 展开 `compile_commands.json`（默认读取当前 profile 的 `<build_dir>/compile_commands.json`，未传 `--output` 或传 `--in-place` 时原地原子写回，幂等且自动跳过已展开条目与汇编文件），把 wrapper 隐藏的 `--target`/`-DSYLIXOS`/ABI 标志/头路径写入条目并过滤 Clang 不兼容的 GCC 专有标志，供 `clang-tidy` / `clangd` 直接使用。
- `cmake` 配置阶段自动注入自包含 `toolchain.cmake`、`CMAKE_BUILD_TYPE` 及当前 profile 的 `cmake_defines`/`cmake_args`；传入 `--build` / `--install` 时直接透传（目标根前缀自动补 `DESTDIR`）。CMake 4.x 下旧上游工程可传 `--policy-min 3.5`。
- `run` 在隔离交叉环境下执行 Make / Autotools / GYP / 自定义脚本：设置 `PATH`、`CC/CXX/AR/RANLIB/NM/STRIP`、`PKG_CONFIG_LIBDIR`、`SYCC_*`/`SYCC_DEP_*` 并清除 `PKG_CONFIG_PATH`，同时保留宿主 `BUILD_CC`/`CC_FOR_BUILD` 与 `BUILD_CXX`/`CXX_FOR_BUILD`。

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
  [--kind auto|app|so|ko] [--x18 warn|fail|off] [--fast] [--strict] [--json]
```

- 省略 `targets` 时自动读取 `.sycc/config.toml` 的 `[verify].targets`。
- `--compare-base` 可对照多套 Base 检查跨版本符号兼容；`--fast` 跳过耗时的指令级扫描；`--strict` 将所有 `WARN` 升级为 `FAIL`。

### Armory 打包与发布

```bash
sycc package [--arch <plat>...] [--base <base>] [--profile <name>] [--dep-prefix <dir|alias>...] \
  [--out-dir <dir>] [--package <name>...] [--version <ver>] [--skip-verify] [--allow-build-meta] [--json]
sycc publish <armory.json|dir> [--repo <alias>] [--access public|visible|private] \
  [--dry-run] [--force] [--tag <tag>...] [--no-verify-info] [--json]
```

- `package` 按 `[[armory]].profile`（CLI `--profile` 可临时覆盖）定位对应命名 profile 的 `install_dir` 与依赖闭包（含 `scoped` 依赖），按显式白名单在临时 staging 目录打包可复现 USTAR `.tar.gz`（支持 `SOURCE_DATE_EPOCH`），保留原构建目录未剥离符号的 ELF 供 GDB 使用；默认执行 strip 前校验、交叉 `strip`（校验 `PT_LOAD` 段哈希不变）、strip 后校验及沙箱解压后校验，输出干净的 `armory.json`、`README.md` 与 `SHA256SUMS`。
- `publish` 要求 `armory >= 2.2.0`，强制先执行 `armory publish --dry-run --json --no-input` 预检，默认拒绝覆盖已有版本，发布后默认回查远端 `armory info`（`--no-verify-info` 跳过）。实际发布须先获授权。

## 诊断与环境变量排错

| 环境变量 | 作用与使用场景 |
| --- | --- |
| `SYCC_TRACE=1` | wrapper 向 stderr 打印 `[sycc-trace] mode=... cmd=...`，核对重写后的真实工具链路径与编译/链接参数 |
| `SYCC_TARGET_KIND=app\|so\|ko\|raw` | 强制覆盖链接模式识别（`so` 同 `shared`，`ko` 同 `kernel`）；`raw` 完全透传原参数不做改写，用于非标准脚本误判或特殊探测 |
| `SYCC_ALLOW_ANON_VERSION_SCRIPT=1` | 仅在确认上游 `--version-script` 为纯匿名本地符号隐藏脚本（无 GNU 符号版本节点）时放行 |
| `SYCC_REFRESH_DEPS=1` | 强制联网查询远端刷新 SemVer 范围与 `latest` 依赖缓存（默认优先本地缓存离线解析） |
| `SYCC_NO_CCACHE=1` | 单次禁用 wrapper 内置 `ccache` |
| `SYCC_QUIET_CCACHE_WARN=1` | 静默检测到外层 `CCACHE_DISABLE=1` 时的告警（优先移除外层 `CMAKE_*_COMPILER_LAUNCHER=ccache`） |
| `SYCC_BASE` / `SYCC_CONFIG` / `SYCC_COMPILER_ROOT` | 覆盖默认 Base、本机配置文件路径与交叉工具链根目录 |
