# Armory 制品与包管理

仅查手册时读取 [docs.md](docs.md)。项目侧 `-devel` 依赖拉取与 `.sycc/` 打包发布优先用独立的 `sycc` 技能；板端运行验证见 [board.md](board.md)。

## 软件包检索与远端安装

### 检索与装前核验

- 移植第三方依赖或板端缺工具时，先 `armory search <keyword>`（未命中用 `armory repo ls` 查其他仓库）。缺基础 POSIX 命令优先看 `@sylixos/binutils`（常用命令合集，非 GNU ELF 工具链），安装前用 `armory doc @sylixos/binutils --readme-only` 核对清单。
- 区分远端可安装包（`installable: true`）与本机开发包（`*-devel`，`installable: false`）；后者经 `sycc dep fetch`、`armory get` 或旧 `rl-package install`，不走 `armory install`。
- 装前只读核验：`armory info <pkg>`、`armory doc <pkg> --armory-json-only`（核对 `platforms` 与 `minSupportedVersion`）、`armory dep ls <pkg>`、`armory platform list` / `armory arch list`、`armory remote ls` / `armory list -r <alias>`。

### 非交互安装

非 TTY 下显式传别名、平台与架构（必要时锁 `@<ver>`），先 `--dry-run` 再装：

```bash
armory install <package-spec> -r <alias> -p <platform> -a <arch> --dry-run --no-input --json
armory install <package-spec> -r <alias> -p <platform> -a <arch> --no-input --json
```

- `-p`/`-a` 取自 `armory doc`（如细分核型对 `arm64-generic` 包不显式指定易误选）。换板或升级后探测异常先 `armory remote clear-cache <alias>`。
- `-f`/`--force` 会跳过兼容性与覆盖检查，须先经 `--dry-run` 并获授权再使用。
- `--json` 单一 JSON 写 stdout（进度走 stderr），退出码 `0` 成功 / `1` 业务错误 / `2` 用法错误，判错看 `error.code`。安装默认执行 `.amr` 脚本（可加 `-n`/`--skip-unpack` 或 `--ignore-scripts`），离线用 `--from-local <path>`。

### 参数陷阱与操作边界

- `install` 与 `get`/`publish` 选项不互通：`install` 用 `-p`/`-a` 平台架构、`-r` 远端目标；`get` 用 `-P`/`-A` 平台架构、`-r` 仓库别名；`get` 与 `publish` 的 **`-h` 表示 `--host` 而非帮助**（查帮助用 `--help`）。`uninstall` 不支持 `--json`，`-f` 跳过全部校验。
- 安装/卸载与增改 `remote`/`repo` 须已授权。凭据经 `ARMORY_TOKEN`/`ARMORY_REPO` 注入，不入命令行或日志；`armory whoami --json` 中 `valid: null` 表示未知而非已过期。退出码 `0` 不代表运行可用，须结合 `armory list -r <alias>` 与目标实测。

## 移植软件版本命名（SemVer）

上游移植推荐 `<上游核心版本>-sylixos.<N>`（如 `3.43.0-sylixos.1`）：
- 核心版本补齐补丁段（`3.43` -> `3.43.0`），不为避冲突递增上游核心版本；`N` 从 `1` 起无前导零，核心变更后重置为 `1`。
- Armory 服务端自动剥离前导 `v`（本地 Git Tag 可保留）；构建日期/commit/工具链记入发布证据，不附在正式版本号。
- `sylixos.N` 属预发布后缀（排序低于裸版本），下载按精确版本指定；仅 `+build-meta` 不同的版本服务端视为等价，Tag 只是别名而非快照。

## 打包与发布边界

- 已有 `.sycc/config.toml` 的工程优先使用 `sycc package` / `sycc publish`（见独立的 `sycc` 技能）；手工/非 `sycc` 工程走原生 CLI。
- `armory init [<@ns>/]<pkg>[@<ver>] --no-input --json` 默认模板 `installable: false`、`platforms: Generic/noarch`，发板端运行时包须改实际平台与架构。`README.md` 只面向使用者（不写内部构建/发布流程），单独修正用 `armory update-readme <pkg>`。
- 发布前跑 `armory platform validate`、`armory arch validate` 与 `armory publish --dry-run --json --no-input <armory.json>`；首次发布须在授权下显式 `--repo` 与 `--access`；发布后用 `armory info --json` 与 `armory get --no-dep` 回查。
- 脚本支持 `--force` 不代表发布授权；远端部分发布失败时本地回滚不影响远端，须先查远端状态再决定重试。
