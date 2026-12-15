# Armory 制品与包管理

仅查询手册用法或 API 时读取 [docs.md](docs.md)，不进入安装、打包或发布流程。目标端命令执行与运行验证见 [board.md](board.md)。

## 软件包检索与远端安装

### 检索与装前核验

- **先查现成制品**：目标板缺少命令行工具、运行时库或中间件，或准备移植/补齐第三方依赖前，先用 `armory search <keyword>`（支持 `--page-num`、`--page-size`）检索可用包，避免重复移植或手写替代。若当前源未命中，先用 `armory repo ls` 确认是否存在其他已配置仓库（如公有/私有源）。
- **常用命令行工具集优先看 `@sylixos/binutils`**：需在目标板补齐 Unix/POSIX 基础命令行工具时，可直接安装 `@sylixos/binutils`（注意它并非 GNU ELF 工具链，而是面向 SylixOS 的常用命令行工具合集，涵盖文件/目录、文本处理、管道串联、哈希校验、网络测试、进程诊断、定时任务等大类）。该包版本迭代会增删具体命令，且 README 包含 SylixOS 专属用法与已知限制，因此技能不写死完整命令清单：按需查找特定命令或确认用法前，先用 `armory doc @sylixos/binutils --readme-only` 实时核对当前版本工具列表与注意事项；若已明确要补齐整套常用工具，核对平台与架构后直接安装即可。
- **区分可安装包与开发包**：仓库中同时存在可远端安装的运行时包（`installable: true`）与仅用于本机构建/开发的包（如 `*-devel` 头文件、SDK、宿主工具链，`installable: false`）。后者用 `armory get` 下载到本地，不走 `armory install`。
- **只读核验元数据与目标状态**：安装前先用 `armory info <package-spec>` 查看版本、Tag 与是否可安装；用 `armory doc <package-spec> --armory-json-only`（或 `--readme-only`）在不下载制品的情况下核对精确的 `platforms`（`name`、`arch`、`minSupportedVersion`）、`installable`、安装说明与依赖；用 `armory dep ls <package-spec>` 查依赖树。标准平台与架构名可用 `armory platform list`、`armory arch list` 核对；远端别名与目标已安装包先用 `armory remote ls`、`armory list -r <alias>` 确认。

### 非交互与脚本化安装

非 TTY 或自动化执行时，交互式 `select` 会导致阻塞或失败。显式传入目标别名、精确平台与架构（必要时锁定 `@<version>`），先 `--dry-run` 预检再执行安装：

```bash
armory install <package-spec> -r <alias> -p <platform> -a <arch> --dry-run --no-input --json
armory install <package-spec> -r <alias> -p <platform> -a <arch> --no-input --json
```

- `-p` / `-a` 须取自 `armory doc` 声明的值并与目标系统、架构及 `minSupportedVersion` 匹配（例如目标上报细分核型而包仅提供 `arm64-generic` 等通用架构时，不显式指定易触发交互选择或误选变体）。目标换板或升级后若平台/架构探测异常，先执行 `armory remote clear-cache <alias>`。
- `-f` / `--force` 会跳过交互确认并将选择交给客户端，虽能减少提示，但**不能替代** `-p` / `-a` / `-r`（参数缺失或变体歧义时仍可能触发选择或失败），且会绕过覆盖与兼容性确认；须先经 `armory doc` 与 `--dry-run` 确认风险并获授权后再按需使用。
- `--no-input` 可在缺参时快速失败而非挂起；`--json` 将单一 JSON 写到 stdout（仓库提示与进度走 stderr）。不同版本 CLI 对 `--no-input`、`--dry-run`、`--json`、`doc` 的支持存在差异，遇未知选项以本机 `armory <cmd> --help` 为准。
- 安装默认解包 `.tar.gz` 并执行包内 `.amr` 脚本（按需用 `-n` / `--skip-unpack` 或 `--ignore-scripts` 控制）；离线环境可用 `--from-local <path>` 从本地包安装。

### 参数陷阱与操作边界

- `install` 与 `get` / `publish` 选项含义和大小写不互通：`install` 用 `-p`/`-a` 指定平台/架构、`-r` 指定远端目标别名（`--remote`）；`get` 用 **`-P`/`-A`** 指定平台/架构、`-r` 指定**仓库别名**（`--repo`），且 `get` 与 `publish` 中 **`-h` 表示 `--host` 而非帮助**，查看帮助须用 `--help`。`uninstall`（`armory uninstall <package-spec> -r <alias>`）不支持 `--json`，其 `-f` 会跳过全部校验。
- 对目标执行安装/卸载以及新增或切换 `remote`/`repo` 均须在已授权范围内；凭据不写入命令行参数或日志（优先复用既有登录态，用 `armory whoami --json` 检查，注意 `valid` 为 `null` 表示未知而非已过期，或经 `ARMORY_TOKEN` / `ARMORY_REPO` 注入）。安装命令退出码 `0` 不代表目标运行可用，完成后须结合 `armory list -r <alias>` 与目标端实测验证（见 [board.md](board.md)）。

## 移植软件版本命名（SemVer）

以下规则仅适用于上游软件移植到 SylixOS 的制品。原生软件或已有明确约定的项目优先遵循自身策略。推荐使用 `<上游核心版本>-sylixos.<N>`（如 `3.43.0-sylixos.1`）。

- 核心版本取自可复核的上游版本，缺少补丁段时补零（如 `3.43` 补为 `3.43.0`）。不为避开冲突或表示移植修复而递增上游核心版本。
- `N` 为无前导零正整数。首次移植从 `1` 起，同上游核心后续修订递增，上游核心变更后重置为 `1`。
- 构建日期、commit 与工具链信息记入发布证据，不附加到正式版本号。已发布的历史日期版本保留，不自行覆盖、迁移或撤回。
- `sylixos.N` 属 SemVer 预发布后缀，排序低于同核心裸版本。下载时按精确版本指定，`latest` 以远端实际解析为准。
- Armory 将仅 `+build-meta` 不同的版本视为等价，Tag 是分发别名而非二进制快照。不得用日期元数据或 Tag 替代独立修订。

## 打包、解包与发布边界

包名、平台、最低系统版本、文件布局与发布脚本以当前项目配置和 CLI `--help` 为准。

- 打包时核对配置、归档文件名与说明中的版本一致，检查架构、依赖与符号规范。执行 `strip` 须保留原始符号产物，并使用匹配架构和 ABI 的工具。
- 解包与安装前先在临时目录核对归档成员、权限、符号链接与解包结果。仅项目明确采用根目录安装布局时才制作对应包。
- 脚本支持 `--force` 不代表发布授权。调用 release 脚本前先查是否自动改版本、提交 Git 或打 Tag。
- 修改 CLI 配置前保存旧值并在结束后恢复。远端部分发布失败时，本地回滚不影响远端，须先查远端状态再决定是否重试。
