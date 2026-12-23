---
name: sycc
description: SylixOS 交叉编译工具集 sycc 的配置、脚手架创建、环境体检、Base/klib/BSP 隔离构建、板端部署与部署清单、应用/库/.ko 构建、静态分析导出、离线 ELF/ABI 校验、.rlproject 迁移与 Armory 打包发布。触发场景：使用或配置 sycc 与 .sycc/config.toml（kind = app|lib|ko|mixed|base|klib|bsp）、sycc create 新建工程、sycc device/deploy 上传产物到开发板、执行 sycc doctor 检查工具链物理路径与许可证、通过 sycc base build/register/unpack/inspect/diff/deploy-list 构建管理多平台 Base 及板端运行态部署视图（deploy/<PLAT>/<Profile>/ 与 deploy-manifest.json）、构建内核静态库（sycc klib build）与 BSP（sycc bsp build/verify）、多架构交叉编译应用/共享库/.ko（CMake/Autotools/Make/GYP/Custom）、管理命名多 Profile 与 global/scoped 分层只读依赖（sycc dep fetch）、执行 sycc verify（含 --base-self-check）离线校验、导出 sycc compile-db / --clang-args、从 .rlproject/.armoryrc.json 迁移至 .sycc/，或经 sycc package / sycc publish 打包发布 Armory 制品。不负责板端运行调试、串口与 GDB（sydb/Telnet/GDB）、AcoHub/离线手册检索、通用 C/C++ API 移植差异、旧 rl-* 工作区维护或远端 armory search/install（归 sylixos 技能）。
---

# sycc

`sycc` 为 SylixOS 应用、共享库、内核模块以及 Base / klib / BSP 隔离交叉构建、环境体检、离线 ELF/ABI 校验、`.rlproject` 迁移与 Armory 打包发布的首选工具（纯 Rust 单二进制，默认 `~/.local/bin/sycc`，零 `.realevo/` 耦合且不改动系统 CMake 目录）。

## 核心架构与只读边界

1. **工具链体检与 12 架构 ABI 注册表**：内置 12 架构（13 套 GCC 交叉工具链、64 条标准平台）ABI 规则与 Clang 安全标志过滤，自动定位 `/opt/acoinfo/realevo-stream/compiler`、`SYCC_COMPILER_ROOT` 或 `PATH`。`sycc doctor` 额外校验 `cc1` 物理实路径 `/compiler/` 规则、`lcsproxy` SysV SHM `0x348651fe` 与 `senseshield` 状态、一等架构零落盘 `cc1` 探针、`dtc`、CMake 补丁残留与 `armory` 子命令能力。
2. **Base 隔离构建、双层元数据与板端部署视图**：`sycc base build` 只读消费源 Base，隔离构建规范多平台目录、根索引 `.sycc-base.json` 与槽位 ABI 契约 `.sycc-abi.json`（存量 Base 经只读探针推演并缓存至 `$XDG_CACHE_HOME/sycc/inferred-abi/`），同时产出仅含已 strip 运行态文件的 `<out>/deploy/<PLAT>/<Profile>/` 与 `deploy-manifest.json`。配合 `sycc base register/unpack/inspect/diff/deploy-list` 管理 Base 并产出标准 `local_path`/`board_path` 清单供按需增量同步；板端实际上传、运行与调试仍由 `sylixos` 技能（`sydb`）负责。
3. **`Base (RO) -> klib (RO) -> BSP` 单向只读链**：下游严禁触发 Base 构建或清理，ABI 参数统一从 `.sycc-abi.json` 展开并强校验 `base_abi_hash == base.abi_hash`。`sycc klib build` 支持 `source` 与 `prebuilt-unpack` 并写入 `.sycc-klib.json`；`sycc bsp build/verify` 屏蔽 `WORKSPACE_*` 两步防竞态编译、运行可选 `[bsp.post_build]`，并离线校验 `.elf`/`.dtb`/boot image 与 ABI 哈希。
4. **分层只读依赖、命名多 Profile 与 Multicall Wrapper**：`global`/`scoped` 依赖支持 `_noarch_raw/` 共享原料缓存、三类布局按平台投影、SemVer 范围与 `latest` 本地缓存优先离线解析及头目录过滤；`.sycc/config.toml` 支持 `kind = "app" | "lib" | "ko" | "mixed" | "base" | "klib" | "bsp"` 与命名 `[profiles.<name>]`；底层 wrapper 区分 `Standard`（App/`.so`/`.ko`）与 `BasePassthrough`（Base/klib/BSP），支持 `git worktree` 并发构建。

## 工程布局与配置优先级

```text
.sycc/
├── config.toml        # 工程构建、多 Profile、分层依赖、Base/klib/BSP、校验与 [[armory]] 配置（禁止宿主机绝对路径）
├── SYLIXOS.md         # 面向维护者与 Agent 的移植与构建记录（不入 Armory 包）
├── ARMORY_README.md   # 面向板端使用者的包说明（打包时作为包内 README.md；base/klib/bsp 工程不生成）
└── out/               # 本地 profiles、构建、安装、Base/klib/BSP 与 dist 产物（加入 .gitignore）
```

- 本机配置位于 `~/.config/sycc/config.toml`（可由 `SYCC_CONFIG` 或 `XDG_CONFIG_HOME` 覆盖，`sycc base register` 可原子写入 `[bases]`）。
- 参数优先级：`CLI > 环境变量（SYCC_BASE 等）> .sycc/config.toml > ~/.config/sycc/config.toml`。

## 参考文档

| 主题 | 参考 |
| --- | --- |
| 本机与工程 `.sycc/config.toml`（含 `install_prefix`、`[deploy]`、`[devices]` 与 `base`/`klib`/`bsp` 字段表）、全部子命令（`create`/`device`/`deploy`/`doctor`/`base`/`klib`/`bsp`/`build`/`env`/`compile-db`/`dep`/`verify`/`package`/`publish`）、板端部署视图与环境变量排错 | [config-and-cli.md](references/config-and-cli.md) |
| 底层机制（`cc1` 路径与 `lcsproxy` SHM、双层 Base 元数据与只读探针缓存、`BasePassthrough` multilib 补齐、`libstdc++.so` emutls 校验、`--base-self-check` 规则）与 SylixOS ABI 避坑点 | [abi-and-troubleshooting.md](references/abi-and-troubleshooting.md) |

## 高频核心约束

- ACOINFO GCC 工具链物理路径必须包含 `/compiler/` 目录段（软链无法绕过 `cc1` 校验）；`lcs_type = server` 时可卸载 `senseshield`，但不可停止 `lcsproxy`（SysV SHM `0x348651fe`）。
- `Base (RO) -> klib (RO) -> BSP` 严禁越层写脏上游；下游与上游 `abi_hash` 不匹配必须重编上游对齐，不要绕过校验。
- 用户态 App 必须保持 `-Wl,-shared -fPIC -shared`，严禁切 `-pie`（否则内核直供符号会坍塌为 `R_*_NONE` 导致实板 `SIGILL`）；共享库 `.so` 严禁链接 `libvpmpdm.so`。
- `sycc verify --base-self-check` 仅用于 Base 系统库自检，绝不豁免 X86_64 red-zone 或 ARM64 `x18` 违规。
- 禁止在 CMake 或环境中叠加外层 `CMAKE_C_COMPILER_LAUNCHER=ccache` / `CMAKE_CXX_COMPILER_LAUNCHER=ccache`；wrapper 已内置驱动 `ccache` 并自动注入 `CCACHE_BASEDIR`。
- 存在 OpenSSL / BoringSSL 等同名头文件冲突时，使用 `scope = "scoped"`（或 `[deps.scoped_prefixes]`），仅通过 `SYCC_DEP_<ALIAS>_{ROOT,INCLUDE_DIR,LIB_DIR}` 绑定目标 target。
- SemVer 范围与 `latest` 默认优先命中本地缓存支持离线解析；需要联网更新远端版本时显式设置 `SYCC_REFRESH_DEPS=1`。
- `.sycc/config.toml` 禁止写入宿主机绝对路径（`[base_build]`、`[klib]`、`[bsp.klibs]` 均须使用别名或相对路径）；正式 Armory 版本默认拒绝 `+build-meta`，仅临时调试时传 `--allow-build-meta`。
