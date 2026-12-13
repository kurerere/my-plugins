# 工作流与数据契约

## 文件布局

所有项目级数据统一放在仓库根的 `.stitch/`（Stitch 官方约定）：

```
项目根/
  .stitch/
    config.json      项目配置（本技能）
    surfaces.json    界面清单（本技能）
    metadata.json    Stitch 项目与界面标识、etag 基线
    DESIGN.md        设计系统（如项目采用）
    designs/         本地快照缓存
```

脚本从当前目录向上查找 `.stitch/config.json` 确定项目根，因此可以在任意子目录执行。

Stitch MCP 及其凭证由宿主负责：技能只读取宿主注入的 `STITCH_MCP_URL`，不把端点或令牌写进项目数据。

## config.json

必填 `projectId`、`devServer`、`depsRoot`；其余按需。完整模板见 `assets/config.example.json`。

| 字段 | 用途 |
| --- | --- |
| `projectId` | Stitch 项目 ID |
| `title` / `projectType` / `deviceType` | 写入 metadata 的项目信息 |
| `depsRoot` | 安装 puppeteer 的目录；monorepo 指向前端子包 |
| `devServer` / `apiServer` | 前端开发地址与后端地址 |
| `proxy.authPort` / `proxy.anonPort` | 已登录与未登录代理端口，由 init 分配 |
| `auth` | 可选。项目登录接口地址、字段名、凭据来源环境变量与语言注入键 |
| `fonts.googleFontsUrl` | 上传前注入的画布预览字体外链；留空只剥离 `@font-face` |
| `designFile` | 设计系统文件路径，用于 `publish --design` |
| `sourceUri` | 界面在 Stitch 中的路径模板，支持字符串或 `{page, overlay}` 对象 |
| `snapshot.*` / `canvas.*` | 可选。覆盖抓取等待、超时与画布布局参数 |

`auth` 示例：

```json
{
  "url": "https://example.com/api/login",
  "method": "POST",
  "usernameField": "username",
  "passwordField": "password",
  "usernameEnv": "APP_USERNAME",
  "passwordEnv": "APP_PASSWORD",
  "language": { "storageKey": "", "value": "" }
}
```

未配置 `auth` 时，代理只透传请求；可用 `AUTH_COOKIE` 直接注入登录态。

## surfaces.json

```json
{
  "slug": "dialog-example",
  "title": "示例弹窗",
  "category": "dialog",
  "route": "users",
  "viewport": "1440x900",
  "steps": [{ "clickText": "新增用户" }, { "wait": 400 }],
  "failApi": false,
  "delayApi": 0,
  "waitUntil": "networkidle0"
}
```

- `slug` 唯一，同时是文件名与画布节点标题来源。
- `category` 取 `page / tab / panel / dialog / state`，决定画布布局。
- `route` 是 hash 路由（不含 `#/`）；`url` 可直接给出完整地址，优先于 `route`。
- `port` 指向代理端口；不写时用 `devServer`。
- `sourceUri` 可覆盖全局路径模板。
- `steps` 支持 `{"wait":ms}`、`{"clickText":"文案"}`、`{"eval":"JS 表达式"}`；`clickText` 未命中即失败。
- `failApi: true` 让除认证接口外的请求全部失败，用于接口故障界面。
- `delayApi` 延迟数据请求，配合 `waitUntil: "domcontentloaded"` 抓加载态。

新增界面先补一条 surfaces，再抓取、上传。修改步骤后重抓该 slug 验证。

## metadata.json

持久化 Stitch 项目与界面标识，结构是本技能的扩展格式：

```json
{
  "projectId": "<stitch-project-id>",
  "title": "My App",
  "projectType": "DESIGN_V2",
  "deviceType": "DESKTOP",
  "lastSyncTime": "2026-12-13T...",
  "designSystem": { "sourceUri": "DESIGN.md", "etag": "..." },
  "screens": [
    {
      "slug": "dashboard",
      "label": "/dashboard",
      "routeKey": "dashboard",
      "sourceUri": "screens/dashboard/index.html",
      "canvasNodeId": "node_...",
      "canvas": { "x": 0, "y": 0, "width": 390, "height": 1891 },
      "file": { "bytes": 290508, "etag": "..." }
    }
  ],
  "overlays": [ ... ]
}
```

`screens` 存页面，`overlays` 存 tab、面板、弹窗与状态。`file.etag` 是与 Stitch 侧比对改动的唯一依据。

## 抓取

`snapshot.ts` 用 Puppeteer 打开页面，把 DOM 序列化为自包含 HTML：

1. 内联样式表与 CSSOM，转换图片为 data URI；
2. 同源 iframe 合并进父文档（跨域默认拒绝，需显式 `--allow-cross-origin-frames`）；
3. `<canvas>` 替换为同尺寸 PNG `<img>`；
4. 移除脚本，保留主题类与字体族声明。

`capture.mjs` 逐条读取 surfaces、拼 URL 与参数、调用 snapshot，并检查退出码与最小体积。失败不产出文件。

## 上传与布局

`publish.mjs`：

1. 连接宿主提供的 `STITCH_MCP_URL`，确认暴露 Stitch 文件工具；
2. 按 sourceUri 上传 HTML，复用已有画布节点；
3. 新节点按快照实际高度创建：页面自上而下排列，局部界面按配置列宽排布，避免裁切；
4. 写回 metadata：slug、sourceUri、canvasNodeId、canvas、file{bytes,etag}；
5. `--design` 时同时上传设计文件并记录其 etag。

先跑 `--dry-run` 检查目标、路径与布局，再真实上传。

## 回流比对

1. 通过 stitch 工具 `file_list` 拉取项目文件列表。
2. 与 metadata 的 `file.etag` 比对，得到变更 slug。
3. `file_get` 取变更文件内容。
4. 找到条目对应的代码位置：`localComponent`，或 surfaces 的 `route` 对应的视图组件。
5. 逐项对照布局、间距、颜色、字体、文案与交互，记录差异清单。
6. 修改代码并按项目规则验证（类型检查、测试、构建）。
7. 更新 metadata 基线与 `lastSyncTime`。

Stitch 返回的 HTML 是渲染态快照，不是组件源码：比对的是视觉结果，落地方式按项目现有组件体系决定。

## 评审回路

1. 画布节点按类别排布，页面在上、局部界面在下。
2. 让 Stitch agent 评审时给出节点 ID。
3. 用 `comment_create_thread` 把意见挂到节点，保留线程与状态。
4. 评审结论逐条映射为代码改动；完成后重新抓取上传，让画布与代码一致。
5. 设计系统改动先落到项目的设计文件，再随 `--design` 上传。

## 验证清单

- 抓取：每个 slug 有产物、体积合理、弹窗类产物包含 `role="dialog"`。
- 上传：`--dry-run` 的路径与布局符合预期；真实上传后 metadata 的 etag 已变化。
- 回流：变更 slug 与代码改动一一对应；基线更新后再次 `file_list` 不再报差异。
- 仓库：config 与快照目录不进入版本库。
