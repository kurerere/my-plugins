# 工作流与数据契约

## 文件布局

脚本从当前目录向上查找 `.stitch/config.json`：

```text
项目根/
  .stitch/
    config.json      项目配置（不入库）
    surfaces.json    界面清单与源码映射（入库）
    metadata.json    projectId、canvasNodeId 与 etag/sha256 基线（入库）
    DESIGN.md        设计系统文档（可选）
    designs/         本地快照缓存（不入库）
    cache/           push-plan / remote-* / baselines / diff-*.md / comments.md（不入库）
```

## config.json 与 surfaces.json

完整字段模板见 [assets/config.example.json](../assets/config.example.json) 与 [assets/surfaces.example.json](../assets/surfaces.example.json)。非显性语义：

- `config.json`：`depsRoot` 为安装 `puppeteer` 的目录（monorepo 自动探测 `apps/*`/`packages/*`）；`auth.mode` 支持 `none | cookie | bearer | storage`（`bearer` 支持 `401` 自动重登与 `localStorage` 注入，无代理直抓时 `capture.mjs` 也会注入 `storage`/`AUTH_TOKEN`）；`fonts.googleFontsUrl` 在剥离本地 `@font-face` WOFF2 data URI 后注入外链以减体积；`sourceUri` 默认 `screens/{slug}/index.html`（支持 `{page, overlay}`）；`canvas.resizeThreshold` 默认 `40` px。
- `surfaces.json`：`url` 优先于 `routeMode + route`；`localComponent` 供 `diff`/`comments` 定位源码；`inlineCanvas` 默认开启（将 `<canvas>` 转为同尺寸 PNG `<img>`），仅刻意跳过时设 `false`；`steps` 支持 `{"wait":ms}`、`{"clickText":"文案"}`、`{"eval":"JS"}`，其中 `clickText` 未命中直接报错退出以防漏抓弹窗/条件态；加载态用 `delayApi` + `waitUntil: "domcontentloaded"`，故障态 `failApi` 覆写 `fetch`（放行 `authPrefixes`、拦截 `apiPrefixes`，不做请求 `abort` 防白屏）。
- 移动端 `SCREEN` 节点在 Stitch 侧有最小 `390x844` 尺寸下限，`publish.mjs` 测量后自动补足。

## metadata.json

记录 `screens`（`category === "page"`）、`overlays`（`tab/panel/dialog/state`）与 `designSystem`：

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

### `.stitch/cache/push-plan.json`

`publish.mjs`（无 `STITCH_MCP_URL` 或带 `--plan`）输出：

- `conflicts`：远端 `etag` 与基线不一致项；未传 `--force` 时返回退出码 `2`。
- `fileSaveBatches`：按最多 10 个文件 / 2MB 分批；每项含 `path`、`mimeType`、`preparedFile`（UTF-8 内容传给 `stitch__file_save`）及可选乐观锁 `etag`。
- `canvasAdd`：新节点 `stitch__canvas_add` 参数（含幂等 `requestId`）。
- `canvasResize`：高度差超阈值的已有节点 `stitch__canvas_resize` 参数（`siblingReflowEnabled: true`）。
- `designSystem`：`--design` 时的 `DESIGN.md` 上传与建节点参数。

### `--record` 输入格式

完成后传入 `publish.mjs --record <file.json>`（或 `--record -` 读标准输入）；也支持扁平 `"savedFiles": [{ "path", "etag", "contentSizeBytes" }]`：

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

脚本自动将 `prepared/<slug>.html` 归一化写入 `.stitch/cache/baselines/<slug>.html`。

## 反向同步与 Token 命令速查

- `sync-pull.mjs status [--remote-files <file_list.json>] [--json]`
- `sync-pull.mjs diff [slug...] [--remote-files <file_get.json>] [--remote-dir <dir>] [--json]`
- `sync-pull.mjs comments [--remote-comments <comment_list_threads.json>] [--all] [--json]`
- `sync-pull.mjs ack [slug...] --from-remote-files <file_get.json> [--design]`
- `sync-pull.mjs ack <slug...> --etag <etag> [--remote-html <path>]`
- `tokens.mjs audit [--json]`
