# RealEvo-Stream

新工程与交叉构建优先使用独立的 `sycc` 技能（旧 `.rlproject` 可用 `sycc migrate` 迁移）。仅维护旧工作区或明确要求 `rl-*` 时按本文操作，选项以本机 `rl-* --help` 为准。

## 工作区与工程（`rl-workspace` / `rl-project`）

- `rl-*` 向上查找 `.realevo/` 定位工作区、`.rlproject/` 定位工程；置于工作区之外（如外部 `git worktree`）执行 `rl-build` 会报 `Not find workspace directory.`。
- 用 `rl-project create --name=<n> --source=<dir|archive|git>` 导入源码，勿手拼 `.rlproject/`；空模板模式（`--template=...`）仅支持 `--type=cmake`。

## 构建与检查陷阱（`rl-build`）

- `build`/`install`/`uninstall` 须显式 `--platforms=<PLATFORM>`；**`rl-build config` 忽略 `--platforms=`**，只读 `.rlproject/.rlconfig` 的 `platform` 字段（冒号分隔，留空展开全部平台并在缺任一工具链时失败）。
- 报 `<arch>-sylixos-elf-gcc not found in PATH` 时将对应 `compiler/<toolchain>/bin` 追加到 `PATH` 末尾，不覆盖宿主原生工具链。
- `--parallel` 须在 `1..$(nproc)` 之间，越界或 `0` 会被回退为 `1`。
- `release` 编译仍带 `-g3 -gdwarf-2`，部署/打包前确认 `--strip=true` 并保留未剥离 ELF 供 GDB。
- 当前 `rl-build package` 仅打印提示不生成归档，打包改走 `sycc package`、`rl-package package` 或原生 Armory（见 [armory.md](armory.md)）。
- 离线校验优先用 `sycc verify`；仅用 `rl-*` 时跑 `rl-build symbolcheck --platforms=<PLATFORM>` 并核对 `readelf -h/-d` 与 `nm -D --undefined-only` 差集。

## 依赖、上传与外部适配器回退

- 开发依赖用 `rl-package install --package=<pkg-devel> --dependent=yes`；打包用 `rl-package package --type=<develop|target|source> --upload=<yes|no>`（发布须先获授权）。
- 无已连接工具且缺本机 `rl-*` CLI 时回退 `python3 <DATA_ROOT>/realevo-stream/scripts/cli.py --help`（详见 `<DATA_ROOT>/realevo-stream/reference.md`）；缺失时如实报告，不借用其他项目工具链。
