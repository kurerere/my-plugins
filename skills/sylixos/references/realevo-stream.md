# RealEvo-Stream

新建移植、交叉编译、离线 ELF/ABI 校验与 Armory 打包优先使用 `sycc`（见 [sycc.md](sycc.md)）；既有 `.rlproject` 工程可用 `sycc migrate` 迁移至 `.sycc/`（默认保留旧文件）。仅在维护旧 RealEvo-Stream 工作区或明确要求使用 `rl-*` 时按本文操作，命令选项以本机 `rl-* --help` 为准。目标端传输与运行见 [board.md](board.md)，远程调试见 [gdb.md](gdb.md)。

## 工作区与目录约束

- `rl-workspace`、`rl-project`、`rl-build` 与 `rl-package` 通过向上查找 `.realevo/` 定位工作区，通过 `.rlproject/` 定位工程。
- 工程必须位于含 `.realevo/` 的工作区内。将工程放在工作区之外（例如独立目录或外部 `git worktree`）执行 `rl-build` 会报 `Not find workspace directory.`。
- 工作区与 Base 工程的初始化和查看使用 `rl-workspace init`、`rl-workspace createbase`、`rl-workspace show`。

## 创建与托管工程（`rl-project`）

- 移植受支持的 C/C++ 项目时，先用 `rl-project create` 生成 RealEvo 工程配置，不要手工拼装 `.rlproject/` 或手抄交叉编译参数。
- 导入外部源码时使用：

```bash
rl-project create --name=<name> --source=<dir|archive|git> [--branch=<branch>] [--type=<type>] [--make-tool=make|ninja] [--debug-level=debug|release] [--version=<ver>]
```

- `--source` 支持本地目录、压缩包与 Git 仓库。源码模式下支持并自动识别 `cmake`（`CMakeLists.txt`）、`automake`（`configure` / `Configure` / `configure.ac` / `configure.in`）、`meson`（`meson.build`）与 `realevo` 工程。
- 新建空模板工程使用 `--template=app|lib|common|ko|...`，模板模式仅支持 `--type=cmake`。
- 创建后自动生成 `.rlproject/.rlconfig`、`.rlproject/params.cfg` 等配置。构建时由 `rl-build` 经 `sylixos-linux-tools` 自动挂载 RealEvo 内置交叉配置（`sylixos.toolchain.cmake`、`sylixos.toolchain.autotools.sh`、`config.site-sylixos`）。
- 修改子目录中的 `CMakeLists.txt` / `configure` 路径、构建级别或构建工具时，使用 `rl-project update`、`rl-project reconfig`、`rl-project show`。

## 构建与检查（`rl-build`）

常用子命令为 `config`、`build`、`install`、`clean`、`all`、`uninstall`、`symbolcheck`。关键边界如下：

- 子命令 `build`、`install` 与 `uninstall` 须显式传入 `--platforms=<PLATFORM>`，例如 `ARM64_GENERIC` 或 `X86_64`。省略时展开工作区全部支持平台。子命令 `rl-build config` 忽略命令行 `--platforms=`，只按 `.rlproject/.rlconfig` 的 `platform` 字段（冒号分隔，例如 `ARM64_GENERIC:X86_64`）过滤平台列表。`platform` 留空会展开工作区全部平台，并在缺少任一工具链时失败。
- 若报 `<arch>-sylixos-elf-gcc not found in PATH`，先将 RealEvo 安装目录下对应 `compiler/<toolchain>/bin` 加入 `PATH`。多架构 `Makefile` 仅为 SylixOS 目标把对应工具链目录追加到 `PATH` 末尾，保留用户显式 `PATH` 优先级且不改动宿主原生构建目标。
- `--parallel` 须传 `1` 到 `$(nproc)` 之间的正整数。传入 `0` 或越界值会被拒绝并回退为 `1`。
- 构建类型由 `.rlproject/.rlconfig` 的 `debug_level` 决定。`release` 编译仍携带调试符号（如 `-g3 -gdwarf-2`），不执行 strip 会使产物体积显著增大；部署或打包前确认 `--strip=true`，并另行保留未剥离符号的 ELF 供 GDB 调试。
- 构建完成后优先用 `sycc verify` 做全量离线校验（见 [sycc.md](sycc.md)）；仅使用 `rl-*` 时运行 `rl-build symbolcheck --platforms=<PLATFORM>`，配合交叉 `readelf -h`、`readelf -d` 与 `nm -D --undefined-only` 核对目标架构、动态依赖及当前 SDK `symbol.c`、`libvpmpdm.so`、`libcextern.so` 导出差集，确认不依赖未加载的可选 `.ko` 模块符号。
- 当前版本 `rl-build package` 只打印完成提示而不生成归档，实际打包优先走 `sycc package`（见 [sycc.md](sycc.md)）或 `rl-package package` / 原生 Armory 打包流程（见 [armory.md](armory.md)）。

## 依赖安装与设备上传

- 第三方开发依赖（`*-devel`）通过 `rl-package install --package=<pkg-devel> --dependent=yes` 安装到工作区 `.realevo/arch`，并登记在 `.realevo/depend_armory.json`。
- 产出开发包、目标包或源码包使用 `rl-package package --type=<develop|target|source> --upload=<yes|no> ...`，上传与发布须先获授权。
- 向已配置设备传文件可用 `rl-upload` / `rl-device`，参数以 `--help` 为准。

## 外部适配器回退

当前环境无已连接工具且缺少本机 `rl-*` CLI 时，再使用本机外部适配器（不随本技能分发）：

```text
python3 <DATA_ROOT>/realevo-stream/scripts/cli.py --help
```

子命令与参数以 `--help` 和 `<DATA_ROOT>/realevo-stream/reference.md` 为准。IDE、CLI 或适配器缺失时如实报告，不借用其他项目工具链，不持久化凭据。
