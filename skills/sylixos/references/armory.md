# Armory 制品与包管理

仅查询手册用法或 API 时读取 [docs.md](docs.md)，不进入安装、打包或发布流程。项目侧 `-devel` 依赖拉取、自动化打包与安全发布优先使用 `sycc`（`sycc dep fetch`、`sycc package`、`sycc publish`，见 [sycc.md](sycc.md)）；目标端命令执行与运行验证见 [board.md](board.md)。

## 软件包检索与远端安装

### 检索与装前核验

- 目标板缺少命令行工具、运行时库或中间件，或准备移植第三方依赖前，先用 `armory search <keyword>`（支持 `--page-num`、`--page-size`）检索现成包。当前源未命中时，用 `armory repo ls` 检查其他已配置仓库。
- 目标板缺少基础 POSIX 命令行工具时，优先看 `@sylixos/binutils`（面向 SylixOS 的常用命令行工具合集，不是 GNU ELF 工具链）。命令清单与限制随版本变化，查找特定命令前用 `armory doc @sylixos/binutils --readme-only` 实时核对；需补齐整套工具时，核对平台与架构后直接安装。
- 区分远端可安装包（`installable: true`）与本机开发包（如 `*-devel` 头文件、SDK、宿主工具链，`installable: false`）。开发包优先经 `sycc dep fetch` 拉取至只读缓存（见 [sycc.md](sycc.md)），或用 `armory get` 下载 / `rl-package install` 装入旧工作区，不走 `armory install`。
- 安装前只读核验：`armory info <package-spec>` 查版本与可安装状态；`armory doc <package-spec> --armory-json-only`（或 `--readme-only`）在不下载制品的情况下核对 `platforms`（`name`、`arch`、`minSupportedVersion`）、`installable`、说明与依赖；`armory dep ls <package-spec>` 查依赖树；`armory platform list`、`armory arch list` 核对标准名称；`armory remote ls`、`armory list -r <alias>` 确认目标别名与已安装包。

### 非交互与脚本化安装

非 TTY 或自动化执行时，交互式选择会阻塞或失败。显式传入目标别名、精确平台与架构（必要时锁定 `@<version>`），先 `--dry-run` 预检再安装：

```bash
armory install <package-spec> -r <alias> -p <platform> -a <arch> --dry-run --no-input --json
armory install <package-spec> -r <alias> -p <platform> -a <arch> --no-input --json
```

- `-p` 与 `-a` 取自 `armory doc` 声明值并与目标系统、架构及 `minSupportedVersion` 匹配（例如目标上报细分核型而包仅提供 `arm64-generic` 时，不显式指定易触发选择或误选）。目标换板或升级后若平台探测异常，先执行 `armory remote clear-cache <alias>`。
- `-f` / `--force` 会跳过交互确认并绕过覆盖与兼容性检查，不能替代 `-p` / `-a` / `-r`。须先经 `armory doc` 与 `--dry-run` 确认风险并获授权后再使用。
- `--no-input` 在缺参时快速失败；`--json` 将单一 JSON 写到 stdout（日志和进度走 stderr）。退出码 `0` 表示成功、`1` 表示业务错误、`2` 表示用法错误，脚本判错依据 stdout JSON 的 `error.code`。不同版本 CLI 选项支持存在差异，遇未知选项以本机 `armory <cmd> --help` 为准。
- 安装默认解包 `.tar.gz` 并执行包内 `.amr` 脚本（按需用 `-n` / `--skip-unpack` 或 `--ignore-scripts` 控制）；离线环境可用 `--from-local <path>` 从本地包安装。

### 参数陷阱与操作边界

- `install` 与 `get` / `publish` 的选项含义和大小写不互通：`install` 用 `-p`/`-a` 指定平台/架构、`-r` 指定远端目标别名（`--remote`）；`get` 用 `-P`/`-A` 指定平台/架构、`-r` 指定仓库别名（`--repo`）；`get` 与 `publish` 中 `-h` 表示 `--host` 而非帮助，查帮助须用 `--help`。`uninstall`（`armory uninstall <package-spec> -r <alias>`）不支持 `--json`，其 `-f` 会跳过全部校验。
- 目标安装/卸载以及新增或切换 `remote`/`repo` 须在已授权范围内。凭据不写入命令行参数或日志（优先复用既有登录态，用 `armory whoami --json` 检查，`valid` 为 `null` 表示未知而非已过期；自动化场景经 `ARMORY_TOKEN` / `ARMORY_REPO` 注入）。退出码 `0` 不代表运行可用，完成后须结合 `armory list -r <alias>` 与目标端实测验证（见 [board.md](board.md)）。

## 移植软件版本命名（SemVer）

以下规则适用于上游软件移植到 SylixOS 的制品，原生软件或已有明确约定的项目优先遵循自身策略。推荐使用 `<上游核心版本>-sylixos.<N>`（如 `3.43.0-sylixos.1`）。

- 核心版本取自可复核的上游版本，缺少补丁段时补零（如 `3.43` 补为 `3.43.0`）。不为避开冲突或表示移植修复而递增上游核心版本。
- `N` 为无前导零正整数。首次移植从 `1` 起，同上游核心后续修订递增，上游核心变更后重置为 `1`。
- Armory 服务端会自动去掉版本号前导 `v`（如 `v1.3.0-sylixos.1` 登记为 `1.3.0-sylixos.1`），本地 Git Tag 可保留 `v`。
- 构建日期、commit 与工具链信息记入发布证据，不附加到正式版本号。已发布的历史日期版本保留，不自行覆盖、迁移或撤回。
- `sylixos.N` 属 SemVer 预发布后缀，排序低于同核心裸版本。下载时按精确版本指定，`latest` 以远端实际解析为准。
- Armory 将仅 `+build-meta` 不同的版本视为等价，Tag 是分发别名而非二进制快照，不得用日期元数据或 Tag 替代独立修订。

## 打包、解包与发布边界

包名、平台、最低系统版本、文件布局与发布脚本以当前项目配置和 CLI `--help` 为准。

- 已有 `.sycc/config.toml` 的工程优先使用 `sycc package` 与 `sycc publish`（见 [sycc.md](sycc.md)）：自动按显式白名单打可复现 USTAR `.tar.gz`、完成 strip 前/后/沙箱解压后三级 `sycc verify`、输出干净 `armory.json`/`README.md`/`SHA256SUMS`，并在发布前强制执行 `--dry-run --json --no-input` 预检。手工维护或非 `sycc` 工程按以下原生 `armory` CLI 流程操作。

- 初始化包目录可用 `armory init [<@namespace>/]<pkg>[@<ver>] --no-input --json`，生成 `<@namespace>/<pkg>/{armory.json, README.md, assets/image}`。默认模板的 `installable` 为 `false`、`platforms` 为 `Generic`/`noarch`，发目标板运行时包时须按实际平台和架构修改。随源码维护包元数据时，可放在项目约定的独立或隐藏目录（如 `.armory/<@namespace>/<pkg>/`），临时打包归档输出到被 Git 忽略的目录。
- 发布到 Armory 的 `README.md` 面向安装使用者，只保留软件简介、安装方式、目标端用法与限制，不写入项目内部构建、打包或发布流程。已发布版本的说明可用 `armory update-readme <package-spec>` 单独修正。
- 打包时核对清单、归档文件名与说明中的版本一致，检查架构、依赖与符号规范。执行 `strip` 须保留原始符号产物，并使用匹配架构和 ABI 的工具。解包与安装前先在临时目录核对归档成员、权限、冗余软链接与解包结果；仅项目明确采用根目录安装布局时才制作对应包。
- 发布前用 `armory platform validate`、`armory arch validate` 校验标准名称，再执行 `armory publish --dry-run --json --no-input <path/to/armory.json>` 过服务端预检。首次发布须在授权范围内显式指定 `--repo <alias>` 与 `--access <public|visible|private>`。发布后用 `armory info --json` 与 `armory get --no-dep` 回查版本、可见性与归档一致性。
- 脚本支持 `--force` 不代表发布授权。调用 release 脚本前先查是否自动改版本、提交 Git 或打 Tag。修改 CLI 配置前保存旧值并在结束后恢复。远端部分发布失败时，本地回滚不影响远端，须先查远端状态再决定是否重试。
