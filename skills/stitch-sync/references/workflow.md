# 工作流与数据契约

## 文件布局

所有项目级数据统一放在仓库根的 `.stitch/`（脚本从当前目录向上查找 `.stitch/config.json`）：

```text
项目根/
  .stitch/
    config.json      项目配置（不入库）
    surfaces.json    界面清单与源码映射（入库）
    metadata.json    Stitch 项目标识、canvasNodeId 与 etag/sha256 基线（入库）
    DESIGN.md        设计系统文档（如项目采用）
    designs/         本地抓取快照缓存（不入库）
    cache/           push-plan / remote-* / baselines / diff-*.md / comments.md（不入库）
```

## config.json

必填 `projectId`、`devServer`、`depsRoot`；完整模板见 [assets/config.example.json](../assets/config.example.json)。

| 字段 | 用途 |
| --- | --- |
| `projectId` | Stitch 项目 ID |
| `deviceType` | `DESKTOP` / `MOBILE` / `TABLET`，决定默认页面宽度与视口 |
| `routeMode` | `history`（默认）或 `hash`，可在单条 surface 覆盖 |
| `depsRoot` | 安装 `puppeteer` 的目录；monorepo 自动探测 `apps/*` / `packages/*` |
| `devServer` / `apiServer` | 前端开发地址与后端地址 |
| `apiPrefixes` / `authPrefixes` | `failApi`、`delayApi` 与代理注入识别的前缀（默认 `['/api']` / `['/auth']`） |
| `proxy.authPort` / `proxy.anonPort` | 代理端口（由 `init.mjs` 分配） |
| `auth` | 支持 `mode: "none" | "cookie" | "bearer" | "storage"`，以及 `authScript`、`language` |
| `fonts.googleFontsUrl` | 上传前注入的画布预览字体外链；剥离本地 `@font-face` 后使用 |
| `designFile` / `designTokens` | `DESIGN.md` 路径与本地 CSS/Tailwind Token 文件列表 |
| `sourceUri` | Stitch 内路径模板（默认 `screens/{slug}/index.html`，支持 `{page, overlay}`） |
| `canvas.resizeThreshold` | 触发 `canvas_resize` 的高度差异阈值（默认 `40` px） |

## surfaces.json

完整模板见 [assets/surfaces.example.json](../assets/surfaces.example.json)。核心字段：

- `slug`：唯一标识，决定本地快照文件名、Stitch 路径和 `requestId`。
- `category`：`page | tab | panel | dialog | state`，决定画布分组排布。
- `route` / `url` / `routeMode`：`url` 优先；否则按 `routeMode` 拼接 `devServer`（或代理 `port`）。
- `localComponent`：本地源码组件/页面路径，供 `diff` 与 `comments` 精准定位改动文件。
- `viewport` / `deviceType`：单界面视口覆盖（如 `"390x844"`）。
- `steps`：交互步骤数组，支持 `{"wait":ms}`、`{"clickText":"文案"}`、`{"eval":"JS"}`；`clickText` 未命中直接失败。
- `failApi` / `delayApi` / `waitUntil`：模拟接口失败与加载态。

## metadata.json

同时记录 `screens`（`category === "page"`）、`overlays`（`tab/panel/dialog/state`）与 `designSystem`：

```json
{
  "projectId": "<stitch-project-id>",
  "deviceType": "DESKTOP",
  "lastSyncTime": "2026-12-13T12:00:00.000Z",
  "designSystem": {
    "sourceFile": "DESIGN.md",
    "sourceUri": "DESIGN.md",
    "canvasNodeId": "node_ds",
    "bytes": 4200,
    "etag": "...",
    "sha256": "..."
  },
  "screens": [
    {
      "slug": "dashboard",
      "label": "/dashboard",
      "sourceUri": "screens/dashboard/index.html",
      "localComponent": "src/pages/DashboardPage.tsx",
      "canvasNodeId": "node_1",
      "canvas": { "x": 0, "y": 400, "width": 1440, "height": 1120 },
      "file": { "bytes": 182400, "etag": "...", "sha256": "..." }
    }
  ],
  "overlays": []
}
```

## 双通道合约（push-plan.json 与 --record）

### 1. `.stitch/cache/push-plan.json`

运行 `publish.mjs`（无 `STITCH_MCP_URL` 或带 `--plan`）生成：

- `conflicts`：远端 `etag` 与基线不一致的冲突列表；存在冲突且未传 `--force` 时脚本返回退出码 `2`。
- `fileSaveBatches`：按最多 10 个文件 / 2MB 分批；每项包含 `path`、`mimeType`、`preparedFile`（读取其中 UTF-8 内容传给 `stitch__file_save`），以及可选乐观锁 `etag`。
- `canvasAdd`：新节点调用 `stitch__canvas_add` 的完整参数（含 `requestId` 保证重跑幂等）。
- `canvasResize`：高度变化超过阈值的已有节点调用 `stitch__canvas_resize` 的参数（`siblingReflowEnabled: true`）。
- `designSystem`：`--design` 时的 `DESIGN.md` `file_save` 与 `canvas_add` 参数。

### 2. `--record` 输入格式

Agent 完成原生 `stitch__*` 调用后，把结果汇总为 JSON 传入 `publish.mjs --record <file.json>`（或 `--record -` 从标准输入读）：

```json
{
  "savedFileResponses": [
    { "fileEntries": [{ "path": "screens/dashboard/index.html", "etag": "etag1", "contentSizeBytes": 182400 }] }
  ],
  "addedNodes": [
    { "sourceUri": "screens/dashboard/index.html", "name": "projects/p/canvasNodes/node_1", "x": 0, "y": 400, "width": 1440, "height": 1120 }
  ],
  "resizedNodes": [
    { "canvasNodeId": "node_2", "width": 1440, "height": 960 }
  ]
}
```

也支持直接传扁平的 `"savedFiles": [{ "path", "etag", "contentSizeBytes" }]`。脚本会自动将 `prepared/<slug>.html` 归一化保存为 `.stitch/cache/baselines/<slug>.html`，作为下次 `status` 和 `diff` 的本地基线。

## 反向同步与评论脚本速查

- `sync-pull.mjs status [--remote-files <file_list.json>] [--json]`
- `sync-pull.mjs diff [slug...] [--remote-files <file_get.json>] [--remote-dir <dir>] [--json]`
- `sync-pull.mjs comments [--remote-comments <comment_list_threads.json>] [--all] [--json]`
- `sync-pull.mjs ack [slug...] --from-remote-files <file_get.json> [--design]`
- `sync-pull.mjs ack <slug...> --etag <etag> [--remote-html <path>]`
- `tokens.mjs audit [--json]`
