---
name: sycc
description: SylixOS 交叉编译工具集 sycc 的配置、构建、静态分析导出、离线 ELF/ABI 校验、.rlproject 迁移与 Armory 打包发布。触发场景：使用或配置 sycc 与 .sycc/config.toml、多架构与多 Base 交叉编译 SylixOS 应用/共享库/.ko（CMake/Autotools/Make/GYP）、管理命名多 Profile 与 global/scoped 分层只读依赖（sycc dep fetch）、执行 sycc verify 离线校验、导出 sycc compile-db / --clang-args 对接 clang-tidy/clangd、从 .rlproject/.armoryrc.json 迁移至 .sycc/，或经 sycc package / sycc publish 打包发布 Armory 制品。不负责板卡操作与调试（sydb/Telnet/FTP/GDB）、AcoHub/离线手册检索、通用 C/C++ API 移植差异、旧 rl-* 工作区维护或远端 armory search/install（归 sylixos 技能）。
---

# sycc

`sycc` 为 SylixOS 应用、共享库与内核模块交叉编译、离线 ELF/ABI 校验、`.rlproject` 迁移与 Armory 打包发布的首选工具（单二进制，默认位于 `~/.local/bin/sycc`，不依赖 `.realevo/` 工作区且不改动系统 CMake 目录）。

## 四层解耦模型

1. 工具链与 12 架构 ABI 注册表：内置 12 套 SylixOS ELF 架构（13 套 GCC 交叉工具链、64 条标准平台）的编译/链接 ABI 规则与 Clang 安全编译标志过滤，自动定位 `/opt/acoinfo/realevo-stream/compiler`、`SYCC_COMPILER_ROOT` 或 `PATH`。
2. 只读 Base SDK 视图与统一符号索引：兼容嵌套布局、扁平裸仓及单/多平台目录，合成内核符号集产出 `app_symbols.rsp`、`so_symbols.rsp` 与 `verify-index.json`（默认不含 `xsiipc.ko`）。
3. 分层只读第三方依赖（`global` / `scoped`）：支持 `_noarch_raw/` 共享原料缓存、三类布局按平台投影、SemVer 范围与 `latest` 本地缓存优先离线解析及头文件子目录过滤，绝不写脏共享 rootfs。
4. 命名多 Profile 与 Multicall Wrapper：在 `.sycc/config.toml` 中声明 `[profiles.<name>]`，构建/安装隔离在 `.sycc/out/<PLATFORM>/<profile>/{build,install}`，底层 wrapper 按内容哈希复用，天然支持 `git worktree` 并发构建。

## 工程布局与配置优先级

```text
.sycc/
├── config.toml        # 工程构建、多 Profile、分层依赖、校验与 [[armory]] 打包配置（禁止宿主机绝对路径）
├── SYLIXOS.md         # 面向维护者与 Agent 的移植与构建记录（不入 Armory 包）
├── ARMORY_README.md   # 面向板端使用者的包说明（打包时直接作为包内 README.md）
└── out/               # 本地 profiles、构建、安装与 dist 产物（加入 .gitignore）
```

- 本机配置位于 `~/.config/sycc/config.toml`（可由 `SYCC_CONFIG` 或 `XDG_CONFIG_HOME` 覆盖）。
- 参数优先级：`CLI > 环境变量（SYCC_BASE 等）> .sycc/config.toml > ~/.config/sycc/config.toml`。

## 参考文档

| 主题 | 参考 |
| --- | --- |
| 本机/工程 `.sycc/config.toml` 示例、全部子命令（`build`/`env`/`compile-db`/`dep`/`verify`/`package`/`publish` 等）与环境变量排错 | [config-and-cli.md](references/config-and-cli.md) |
| 底层机制（`wrapper.cfg`、`SyccSylixOS` 免疫 `CMP0017`、`_noarch_raw`、`verify` 检查域）与 SylixOS ABI / 工程避坑点 | [abi-and-troubleshooting.md](references/abi-and-troubleshooting.md) |

## 高频核心约束

- 用户态 App 必须保持 `-Wl,-shared -fPIC -shared`，严禁切 `-pie`（否则内核直供符号会坍塌为 `R_*_NONE` 导致实板 `SIGILL`）；共享库 `.so` 严禁链接 `libvpmpdm.so`。
- 禁止在 CMake 或环境中叠加外层 `CMAKE_C_COMPILER_LAUNCHER=ccache` / `CMAKE_CXX_COMPILER_LAUNCHER=ccache`；wrapper 已内置驱动 `ccache` 并自动注入 `CCACHE_BASEDIR`。
- 存在 OpenSSL / BoringSSL 等同名头文件冲突时，使用 `scope = "scoped"`（或 `[deps.scoped_prefixes]`），仅通过 `SYCC_DEP_<ALIAS>_{ROOT,INCLUDE_DIR,LIB_DIR}` 绑定目标 target。
- SemVer 范围与 `latest` 默认优先命中本地缓存支持离线解析；需要联网更新远端版本时显式设置 `SYCC_REFRESH_DEPS=1`。
- `.sycc/config.toml` 禁止写入宿主机绝对路径；正式 Armory 版本默认拒绝 `+build-meta`，仅临时调试时传 `--allow-build-meta`。
