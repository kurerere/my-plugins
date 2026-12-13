---
name: stitch-sync
description: 在项目与 Google Stitch 之间双向同步 UI 设计稿。把运行中的界面渲染态抓取上传为 Stitch 画布节点（页面、tab、面板、弹窗、加载/失败态），按 etag 比对 Stitch 侧改动并回写代码，维护界面映射与基线。用户提到 Stitch 设计稿、上传或同步设计、设计稿评审、设计改动落地代码时使用。
---

# Stitch 设计稿同步

把运行中的 UI 渲染成自包含 HTML，上传到 Stitch 项目作为评审底稿；Stitch 上的改动再按 etag 差异回流到代码。脚本不绑定框架，所有项目级数据由项目自己的配置提供。

## 职责边界

- 本技能负责项目级对齐：`.stitch/` 数据、界面清单、抓取、上传、画布布局与 etag 回流。
- Stitch MCP 及其凭证由宿主配置；技能只使用宿主注入的 `STITCH_MCP_URL`，不写端点、不管理令牌。
- 项目登录只用于抓取已登录页面，由 `auth` 配置或运行时 `AUTH_COOKIE` 提供。

## 官方约定

Stitch 技能体系约定把项目数据放在仓库根的 `.stitch/` 目录：

```
.stitch/
  config.json     本项目配置（本技能新增）
  surfaces.json   界面清单（本技能新增）
  metadata.json   Stitch 项目与界面标识、etag 基线（持久化）
  DESIGN.md       设计系统（如项目采用）
  designs/        本地快照缓存
```

Stitch 项目内的文件按官方布局保存为 `screens/<slug>/index.html`，页面标题用路由路径。已有项目可在 `sourceUri` 中保留自己的路径模板。

## 初始化

没有 `.stitch/config.json` 时先运行初始化：

```bash
node <skill-dir>/scripts/init.mjs --project-id <id> [选项]
```

| 选项 | 说明 |
| --- | --- |
| `--dev-server <url>` | 前端开发地址；不传时从 package.json 探测 |
| `--api-server <url>` | 后端地址；默认与 dev-server 相同 |
| `--deps-root <dir>` | 安装 puppeteer 的目录；不传时自动探测 |
| `--design-file <path>` | 设计系统文件；不传时探测 `.stitch/DESIGN.md` 或 `DESIGN.md` |
| `--auth-url <url>` | 项目登录接口；提供后代理可自动登录 |
| `--force` | 覆盖已有配置 |

初始化会生成 `config.json`、`surfaces.json`、`metadata.json`、`designs/`、`README.md`，并把 `config.json` 与 `designs/` 加入 `.gitignore`。端口与依赖根写入项目配置；Stitch MCP 由宿主提供，技能不写入配置。

配置字段与 metadata 结构见 [references/workflow.md](references/workflow.md)。

## 代码 → 设计

在项目根执行（`<skill-dir>` 通常是 `~/.claude/skills/stitch-sync`）：

```bash
# 已登录代理与未登录代理按需各开一个
node <skill-dir>/scripts/dev-proxy.mjs
NO_COOKIE=1 node <skill-dir>/scripts/dev-proxy.mjs

# 抓取（默认 .stitch/designs/<slug>.html，已存在的跳过）
node <skill-dir>/scripts/capture.mjs
node <skill-dir>/scripts/capture.mjs <slug> --force

# 先演练布局，再上传；上传会刷新 metadata.json 基线
node <skill-dir>/scripts/publish.mjs --dry-run
node <skill-dir>/scripts/publish.mjs [slug...]
node <skill-dir>/scripts/publish.mjs --design   # 同时上传设计系统文件
```

- 界面在 Stitch 中的路径由 `sourceUri` 模板决定，已有节点按路径复用，重复上传不会叠加副本。
- 上传分批进行，单批失败只重跑该批 slug。`file_save` 自动退避重试，`canvas_add` 非幂等。
- Stitch agent 声称"已修改"时，以 `file_list` 的 etag 变化为准。

## 设计 → 代码

1. `file_list` 拉取文件，与 `metadata.json` 中每个 slug 的 `file.etag` 比对，差异项即改动界面。
2. `file_get` 取最新 HTML，对照条目的 `sourceUri` / `localComponent` 与当前代码，列出视觉与结构差异。
3. 按差异改代码；设计系统唯一来源是项目的 `designFile`。
4. 更新 `metadata.json` 的 `file.etag`、`bytes` 与 `lastSyncTime`。`publish.mjs` 会自动刷新；手工同步时逐项更新。
5. 改完重抓并跑 `--dry-run`，确认快照与基线一致。

快照只覆盖渲染态：空态、告警、错误等条件分支需要评审时，在 surfaces 条目里用 `steps` 造出状态。

## 评审

- 画布按类别排布：页面在上，`tab / panel / dialog / state` 按列排布；新节点接在现有内容下方。
- 让 Stitch agent 评审时指定节点 ID；意见用 `comment_create_thread` 挂到对应节点。
- 评审结论要落实为代码改动，不能把评论当作已完成。

## 失败处理

- 未找到配置：运行 `init.mjs`；配置缺项会列出具体字段。
- 抓取报 `NOTFOUND`：`steps` 没找到目标元素，核对文案、前置 tab、路由与数据状态；不产出快照。
- 快照过小或空白：检查 dev server、代理登录、接口数据与等待策略（加载态用 `waitUntil: domcontentloaded`）。
- 上传报未提供 MCP：Stitch MCP 由宿主配置，技能只读取 `STITCH_MCP_URL`；不把端点或凭证写进项目配置。
- 上传 503：`file_save` 会重试；`canvas_add` 失败后重跑该批。
- 画布卡片裁切：节点高度按快照实际高度创建；移动端卡片受设备框高度下限约束。

更多坑与判断依据见 [references/pitfalls.md](references/pitfalls.md)。
