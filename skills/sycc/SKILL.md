---
name: sycc
description: SylixOS 交叉编译工具集 sycc 的脚手架创建、项目接入、多架构构建（官方 GCC / Clang 与 GNU ld / ld.lld / mold 链接器、分 profile 切换与多工具链槽位按架构回退）、原生 FTP 产物部署、环境体检、Base/klib/BSP 隔离构建、离线 ELF/ABI 校验、静态分析导出、.rlproject 迁移与 Armory 打包发布。触发场景：新建 SylixOS 工程（sycc create）、已有目录接入或迁移（sycc init/migrate）、配置 .sycc/config.toml（kind = app|lib|ko|mixed|base|klib|bsp）、多架构交叉构建与编译器/链接器/工具链切换（sycc build --platform ... / --all-targets / --compiler clang / --linker auto|gnu|lld|mold / --toolchain <name>）、配置本机 [profiles.<name>] 或 toolchain_order、管理开发板与上传部署构建产物（sycc device、sycc deploy --device ...）、环境体检（sycc doctor）、Base/klib/BSP 隔离构建与部署视图（sycc base build/register/unpack/inspect/diff/deploy-list、sycc klib build、sycc bsp build/verify）、管理多 Profile 与 global/scoped 只读依赖（sycc dep fetch）、离线校验（sycc verify，含 --base-self-check）、导出 compile-db/--clang-args，或 Armory 打包发布（sycc package/publish）。不负责板端运行命令、.ko 模块加载（modulereg）、日志与内核探针、串口与 GDB（归 sylixos 技能）、AcoHub/离线手册、API 移植差异、旧 rl-* 工作区或远端 armory search/install（归 sylixos 技能）。
---

# sycc

`sycc` 是 SylixOS 应用、共享库、内核模块及 Base / klib / BSP 的纯 Rust 交叉构建、离线校验、板端产物部署与 Armory 打包 CLI（默认 `~/.local/bin/sycc`，零 `.realevo/` 耦合，不改动系统 CMake 目录），对接官方 SylixOS GCC 工具链（保留多工具链槽位用于管理多版本官方 RealEvo GCC），并支持可选宿主机 Clang 前端（11 架构）以及 GNU `ld`、`ld.lld`、`mold` 三种链接器。

**职责边界**：`sycc` 与 `sydb` 零互相依赖。工程创建、交叉构建、离线校验、Armory 打包发布及产物上传部署（`sycc deploy`，全架构统一使用内置原生被动模式 FTP，支持顶层目录预检、同目录临时文件原子替换、权限同步、`--verify size|sha256|none` 校验与 `SITE SYNC` 落盘）归 `sycc`；板端运行命令、`.ko` 模块加载（`modulereg`）、日志/内核探针、串口、GDB 与系统排障归 `sylixos` 技能（`sydb` / Telnet）。

## 常见任务 → 直接命令

| 任务 | 命令 |
| --- | --- |
| 新建项目 | `sycc create <name> [--lang c\|cpp] [--kind app\|lib\|ko] [--compiler gcc\|clang]` |
| 已有目录接入 / 旧工程迁移 | `sycc init`（自动检测并迁移 `.rlproject` / `.armoryrc.json`，`--no-migrate` 跳过，`--remove-legacy` 清理旧文件；亦可单独运行 `sycc migrate`） |
| 日常构建 / 清理 | `sycc build --platform arm64 [--compiler gcc\|clang] [--linker auto\|gnu\|lld\|mold] [--toolchain <name>]` / `sycc build --all-targets`（加 `--deploy [<alias\|ip>]` 构建后直接部署）；`sycc clean [--platform <plat>] [--profile <name>] [--build\|--install\|--profiles\|--dist\|--staging\|--all] [--dry-run]` |
| 上传部署到板卡 | `sycc device list`；`sycc deploy --device <alias\|ip> [--dest /tmp/...] [--verify size\|sha256\|none]`（`.ko` 加载 `modulereg` 交由 `sylixos` 技能执行） |
| 离线 ELF/ABI 校验 | `sycc verify <elf> --platform arm64` |
| Armory 打包与发布 | `sycc package` / `sycc publish [--dry-run]` |
| Base / klib / BSP 构建与部署清单 | `sycc base build`、`sycc base deploy-list <base> --platform arm64 --json`、`sycc klib build`、`sycc bsp build` / `sycc bsp verify` |
| 环境诊断 | `sycc doctor` |

- `--platform`（`--arch` 别名）支持 `arm64`/`x64` 等简写或 `sycc targets` 列出的标准平台名。
- 不确定参数时直接运行 `sycc <子命令> --help`；完整配置字段、全部子命令与底层排错查下方两份 `references/`。

## 布局、配置与 `install_prefix`

```text
.sycc/
├── config.toml        # 工程配置：多 Profile、分层依赖、Base/klib/BSP、校验、deploy 与 [[armory]]
├── SYLIXOS.md         # 面向维护者与 Agent 的移植构建记录（不入 Armory 包）
├── ARMORY_README.md   # 面向板端使用者的说明（打包为包内 README.md；base/klib/bsp 不生成）
└── out/               # profiles、build、install、base/klib/bsp 与 dist 产物（入 .gitignore）
```

- **本机配置与优先级**：本机 `[bases]`、`[devices.<name>]`、`[dep_prefixes.<alias>]`、`compiler`/`linker`/`toolchain`/`clang_bin`/`clangxx_bin`/`lld_bin`/`mold_bin`、`[profiles.<name>]`、`toolchain_order` 与 `[toolchains.<name>]` 存放在 `~/.config/sycc/config.toml`（可由 `SYCC_CONFIG` 或 `XDG_CONFIG_HOME` 覆盖）；优先级为 `CLI（--compiler/--linker/--toolchain/--base 等）> 环境变量（SYCC_BASE/SYCC_COMPILER/SYCC_LINKER/SYCC_TOOLCHAIN 等）> 工程 [profiles.<name>] > 工程 [build] / .sycc/config.toml > 本机 [profiles.<name>]（沿 inherits 链） > 本机顶层配置 > toolchain_order / 默认`。
- **单一 `install_prefix` 真相源**：`[build].install_prefix` 联动 `install`、`package`（`[[armory]]` 省略 `include`/`files` 时自动沿用）与 `deploy` 默认板端路径（指定 `--dest` 时自动剥离前缀重定位）。默认值：`app` 为 `/apps/<name>`，`ko` 为 `/lib/modules`（且禁用 strip），`lib` 为 `/usr/local`。

## 高频硬约束

- **工具链物理路径与授权**：ACOINFO 商业版 GCC（`cc1` 含 `ACOINFO_DOCKER_LICENSE`）物理实路径必须包含 `/compiler/`（软链无法绕过校验），`lcs_type = server` 时可卸载 `senseshield` 但不可停止 `lcsproxy`（SysV SHM `0x348651fe`）；非商业版 `cc1` 由 `sycc doctor` 自动识别并豁免 `/compiler/` 路径与 SHM 报错。
- **内核工程严禁使用 Clang、非 GNU 链接器或自定义工具链**：`base` / `klib` / `bsp` 工程严禁使用 Clang、`ld.lld`、`mold` 或自定义/新 GCC 工具链槽位——全局 `~/.config/sycc/config.toml` 的 `compiler`、`linker` 与 `toolchain_order` 在内核工程中自动忽略并固定走原版 ACOINFO GCC + GNU `ld`；CLI（`--compiler clang` / `--linker lld|mold` / `--toolchain`）、环境变量或工程配置显式指定时直接报错拦截。
- **Clang 交叉编译、链接器矩阵（GNU `ld` / `ld.lld` / `mold`）与多工具链回退**：
  - **链接器支持矩阵**：GCC 模式支持 `gnu`/`mold`（默认 `auto` -> `gnu`，显式 `--linker lld` 报错）；Clang 模式支持 `gnu`/`lld`/`mold`（默认 `auto` -> 优先 `lld`，SPARC32 或缺失 `ld.lld` 时回退 `gnu`，同时支持 `-fuse-ld=mold|lld|bfd`）。
  - **Clang 覆盖与优化**：覆盖 11 架构（`csky`/`sw64` 不支持），直接复用解析出的官方 SylixOS GCC sysroot（头、`libstdc++`、CRT、`libgcc`）；`ld.lld` 与 `mold` 链接后复用 `verify-index.json` 执行毫秒级强未定义符号校验（缺失立即删产物并报错，`SYCC_NO_LINK_SYMCHECK=1` 临时关闭）；用户态 App 默认注入匿名导出表（仅导出运行时入口与 ABI 符号及动态 `libstdc++` 可替换分配器，零 `.gnu.version*`）；LTO 链接期透传 `-O*`/`-flto=<N|auto>` 并启用 ThinLTO cache；官方 `crtend.o` 缺失 `.ctors`/`.dtors` 0 终结符时自动按需生成并注入 `crtend0.o`；同 profile 切换编译器/链接器/工具链自动清理旧 CMake 缓存。
  - **`mold` 集成**：支持 `arm64`/`x64`/`x86`/`arm`（其余架构因官方 GCC `.eh_frame` 符号限制、`-G` 不兼容或不支持而被拦截）；GCC + `mold` 通过 `<profile_dir>/ld-shim/{ld,real-ld}` 接管（支持原生 `-flto`，`-r -flto` 与 32 位仿真自动回退 `ld.bfd`）；Clang + `mold` LTO/ThinLTO 自动挂载 `LLVMgold.so`（`-plugin-opt=-emulated-tls`），缺失时报错提示安装或改用 `--linker lld`。
  - **多工具链槽位**：保留 `[toolchains.<name>]` / `toolchain_order`（用于管理多版本官方 RealEvo GCC），未显式指定 `--toolchain` 时按顺序查找并自动回退原版 `acoinfo`；显式指定槽位且目标架构缺失时直接报错不静默降级。
- **`Base (RO) -> klib (RO) -> BSP` 单向只读链**：下游严禁触发 Base 构建或清理；`abi_hash` 不匹配必须重编上游对齐，不要绕过校验。
- **App `-shared` 禁 `-pie` 与 `.so`/自检底线**：用户态 App 必须保持 `-Wl,-shared -fPIC -shared`（切 `-pie` 会导致内核直供符号坍塌为 `R_*_NONE` 引发实板 `SIGILL`）；`profile_dir/bin/` 仅保留带目标前缀的 wrapper 软链（已移除无前缀短名），避免 `PATH` 劫持宿主机 `cc`/`gcc`；共享库 `.so` 严禁链接 `libvpmpdm.so`；`sycc verify --base-self-check` 仅用于 Base 系统库自检，绝不豁免 X86_64 red-zone 或 ARM64 `x18` 违规。
- **禁叠加外层 `ccache`**：wrapper 已内置驱动 `ccache` 并自动注入 `CCACHE_BASEDIR`，禁止在 CMake 或环境中再设 `CMAKE_C_COMPILER_LAUNCHER=ccache` / `CMAKE_CXX_COMPILER_LAUNCHER=ccache`。
- **`scoped` 依赖与离线缓存**：OpenSSL / BoringSSL 等同名头冲突用 `scope = "scoped"`（或 `[deps.scoped_prefixes]`），通过 `SYCC_DEP_<ALIAS>_{ROOT,INCLUDE_DIR,LIB_DIR}` 绑定目标 target（在 CMake 中对 `scoped` 依赖调用 `find_library`/`find_path` 时须加 `NO_CMAKE_FIND_ROOT_PATH`，因 `toolchain.cmake` 设 `CMAKE_FIND_ROOT_PATH_MODE_{LIBRARY,INCLUDE} ONLY` 且 `scoped` 依赖不在 `CMAKE_FIND_ROOT_PATH` 中）；SemVer 范围与 `latest` 默认优先命中本地缓存，需要联网刷新时设 `SYCC_REFRESH_DEPS=1`。
- **部署安全护栏**：`base` 写板端系统目录必须显式传 `--apply-system`（或 `--dest /tmp/...` / `--dry-run`），`bsp` 需显式 `--dest`，`klib` 禁止上板部署。
- **禁止宿主机绝对路径与版本规范**：`.sycc/config.toml`（含 `[base_build]`、`[klib]`、`[bsp.klibs]`）严禁写入宿主机绝对路径（本机路径放 `~/.config/sycc/config.toml`）；正式 Armory 版本默认拒绝 `+build-meta`，仅临时调试传 `--allow-build-meta`。

## 参考文档

| 主题 | 参考 |
| --- | --- |
| 本机与工程 `.sycc/config.toml` 字段表（含 Clang/Linker 与多工具链槽位）、全部子命令（`create`/`init`/`migrate`/`device`/`deploy`/`doctor`/`base`/`klib`/`bsp`/`build`/`env`/`compile-db`/`dep`/`verify`/`package`/`publish`）、板端部署视图与环境变量排错 | [config-and-cli.md](references/config-and-cli.md) |
| 底层机制（商业/开源 `cc1` 识别与 `lcsproxy` SHM、多工具链架构回退与内核隔离、Clang/LLD 接管与 `crtend0.o`、双层 Base 元数据与只读探针缓存、`BasePassthrough` multilib 补齐、`libstdc++.so` emutls 与版本预警、`--base-self-check` 规则）与 SylixOS ABI 避坑点 | [abi-and-troubleshooting.md](references/abi-and-troubleshooting.md) |
