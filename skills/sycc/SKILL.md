---
name: sycc
description: SylixOS 交叉编译工具集 sycc 的脚手架创建、项目接入、多架构构建（官方 GCC / Clang 与 GNU ld / ld.lld / mold 链接器、分 profile 切换与多工具链槽位按架构回退）、原生 FTP 产物部署、环境体检、Base/klib/BSP 隔离构建、离线 ELF/ABI 校验、静态分析导出、.rlproject 迁移与 Armory 打包发布。触发场景：新建 SylixOS 工程（sycc create）、已有目录接入或迁移（sycc init/migrate）、配置 .sycc/config.toml（kind = app|lib|ko|mixed|base|klib|bsp）、多架构交叉构建与编译器/链接器/工具链切换（sycc build --platform ... / --all-targets / --compiler clang / --linker auto|gnu|lld|mold / --toolchain <name>）、配置本机 [profiles.<name>] 或 toolchain_order、管理开发板与上传部署构建产物（sycc device、sycc deploy --device ...）、环境体检（sycc doctor）、Base/klib/BSP 隔离构建与部署视图（sycc base build/register/unpack/inspect/diff/deploy-list、sycc klib build、sycc bsp build/verify）、管理多 Profile 与 global/scoped 只读依赖（sycc dep fetch）、离线校验（sycc verify，含 --base-self-check）、导出 compile-db/--clang-args，或 Armory 打包发布（sycc package/publish）。不负责板端运行命令、.ko 模块加载（modulereg）、日志与内核探针、串口与 GDB（归 sylixos 技能）、AcoHub/离线手册、API 移植差异、旧 rl-* 工作区或远端 armory search/install（归 sylixos 技能）。
---

# sycc

`sycc`（默认 `~/.local/bin/sycc`）是 SylixOS 应用、共享库、内核模块与 Base/klib/BSP 的纯 Rust 交叉构建、离线校验、原生 FTP 部署与 Armory 打包 CLI，零 `.realevo/` 耦合。

**职责边界**：`sycc` 与 `sydb` 零互相依赖。工程创建、交叉构建、校验、打包发布与文件部署（`sycc deploy`）归 `sycc`；板端命令、`.ko` 加载（`modulereg`）、日志/内核探针、串口与 GDB 归 `sylixos` 技能。

## 常见任务

参数细节运行 `sycc <子命令> --help`。`--platform`（别名 `--arch`）支持 `arm64`/`x64` 等简写或 `sycc targets` 列出的标准名。

| 任务 | 命令 |
| --- | --- |
| 新建工程 | `sycc create <name> [--kind app\|lib\|ko] [--lang c\|cpp] [--compiler gcc\|clang]` |
| 已有目录接入 / 迁移 | `sycc init`（自动迁移 `.rlproject`/`.armoryrc.json`）/ `sycc migrate` |
| 构建 / 清理 | `sycc build --platform arm64 [--compiler ...] [--linker ...] [--toolchain ...]` / `sycc build --all-targets` / `sycc clean` |
| 上传部署 | `sycc device list` / `sycc deploy --device <alias\|ip>` |
| 离线校验 | `sycc verify <elf> --platform arm64` |
| Base / klib / BSP | `sycc base build` / `sycc base deploy-list <base> --platform arm64 --json` / `sycc klib build` / `sycc bsp build\|verify` |
| Armory 打包发布 | `sycc package` / `sycc publish [--dry-run]` |
| 环境体检 | `sycc doctor` |

## 布局、配置优先级与 `install_prefix`

```text
.sycc/
├── config.toml        # 工程配置（多 Profile、依赖、Base/klib/BSP、deploy、[[armory]]）
├── SYLIXOS.md         # 维护者移植构建记录（不入 Armory 包）
├── ARMORY_README.md   # 板端使用者说明（打包为 README.md；base/klib/bsp 不生成）
└── out/               # 构建与 dist 产物（入 .gitignore）
```

- **本机配置**：`~/.config/sycc/config.toml`（可由 `SYCC_CONFIG` / `XDG_CONFIG_HOME` 覆盖）。
- **配置优先级**：`CLI > 环境变量（SYCC_*）> 工程 [profiles.<name>] > 工程 [build] > 本机 [profiles.<name>]（沿 inherits 链）> 本机顶层配置 > toolchain_order / 默认`。
- **单一 `install_prefix`**：联动 `install`、`package`（`[[armory]]` 省略 `include`/`files` 时沿用）与 `deploy` 默认板端路径；默认 `app=/apps/<name>`、`ko=/lib/modules`（禁 strip）、`lib=/usr/local`。

## 高频硬约束

- **商业版 GCC 物理路径与授权**：含 `ACOINFO_DOCKER_LICENSE` 的 `cc1` 实路径必须包含 `/compiler/`（软链无效）；`lcs_type = server` 时可卸载 `senseshield` 但不可停 `lcsproxy`（SysV SHM `0x348651fe`）。
- **内核隔离与编译器/链接器矩阵**：`base`/`klib`/`bsp` 固定使用原版 ACOINFO GCC + GNU `ld`，严禁 Clang、`ld.lld`、`mold` 或自定义工具链槽位（全局配置自动忽略，显式指定直接报错）。用户态 Clang 覆盖 11 架构（不含 `csky`/`sw64`），`mold` 仅支持 `arm64`/`x64`/`x86`/`arm`（Clang+`mold` LTO 需 `LLVMgold.so`）；GCC 仅支持 `gnu`/`mold`（显式 `--linker lld` 报错）。
- **禁叠加外层 `ccache`**：wrapper 已内置驱动 `ccache` 并注入 `CCACHE_BASEDIR`，勿设 `CMAKE_*_COMPILER_LAUNCHER=ccache`。
- **`scoped` 依赖与离线缓存**：OpenSSL/BoringSSL 等同名头冲突用 `scope = "scoped"`；CMake 中对其调用 `find_library`/`find_path` 须加 `NO_CMAKE_FIND_ROOT_PATH`。SemVer 范围与 `latest` 默认命中本地缓存，联网刷新设 `SYCC_REFRESH_DEPS=1`。
- **App/SO/ABI 底线**：App 必须保持 `-Wl,-shared -fPIC -shared`（切 `-pie` 会导致内核符号坍塌为 `R_*_NONE` 引发 `SIGILL`）；`.so` 严禁链接 `libvpmpdm.so`；`Base (RO) -> klib (RO) -> BSP` 单向只读链下 `abi_hash` 不匹配必须重编上游。
- **配置与版本规范**：`.sycc/config.toml` 严禁写宿主机绝对路径（除板端 `board_path`）；正式 Armory 版本默认拒绝 `+build-meta`（调试传 `--allow-build-meta`）；实际 `sycc publish` 须先获授权。
- **部署护栏**：`base` 写板端系统目录须显式 `--apply-system`（或 `--dest /tmp/...` / `--dry-run`）；`bsp` 须显式 `--dest`；`klib` 禁止上板部署。

## 参考文档

| 主题 | 参考 |
| --- | --- |
| 本机与工程 `.sycc/config.toml` 模板、子命令关键行为与边界、`SYCC_*` 诊断环境变量 | [config-and-cli.md](references/config-and-cli.md) |
| 工具链识别、Base/`abi_hash`/`libstdc++.so` 排查、`verify --base-self-check` 规则与 SylixOS ABI 避坑 | [abi-and-troubleshooting.md](references/abi-and-troubleshooting.md) |
