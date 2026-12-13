# 坑与判断依据

## 抓取与运行态

- **`canvas` 位图丢失**：`<canvas>` 内容不在 DOM 序列化结果里，`capture.mjs` 默认启用 `--inline-canvas` 将其转为同尺寸 PNG `<img>`；仅在刻意跳过时设 `inlineCanvas: false`。
- **条件分支不可见**：空态、告警、弹窗只有触发渲染才进入 DOM，必须在 `surfaces.json` 用 `steps` 造出状态。`clickText` 未命中直接报错退出，防止产出“没有弹窗的整页快照”。
- **加载态与故障态**：加载态用 `delayApi` + `waitUntil: "domcontentloaded"`；故障态通过 `evaluateOnNewDocument` 覆写 `fetch`，放行 `authPrefixes`、拦截 `apiPrefixes`（不用请求 `abort`，避免整页空白）。
- **认证注入**：`dev-proxy.mjs` 已支持 `cookie`、`bearer`（含 `401` 自动重登与 `localStorage` 注入）、`storage` 与 WebSocket HMR 转发；无代理直抓时 `capture.mjs` 也会把 `storage` / `AUTH_TOKEN` 直接注入 Puppeteer 页面。
- **字体体积膨胀**：本地 `@font-face` 会以 WOFF2 data URI 进入快照（可达数 MB）。`publish.mjs` 上传前会自动剥离并在配置了 `fonts.googleFontsUrl` 时改用外链，既减体积又保持预览字体一致。

## 画布与并发控制

- **冲突不可静默覆盖**：只要远端 `etag` 与 `metadata.json` 基线不一致，说明 Stitch 侧已有设计改动；未解决 Diff 前不得传 `--force` 硬推。
- **幂等与非幂等**：`file_save` 与带 `requestId` 的 `canvas_add` 均可安全重试；不带 `requestId` 的 `canvas_add` 会在画布产生重复卡片。
- **改 `slug` 需谨慎**：画布节点与远端文件按 `sourceUri` 复用，修改 `slug` 会新建文件并在画布留下旧节点。
- **移动端高度下限**：Stitch `SCREEN` 移动端节点要求最小 `390x884`，`publish.mjs` 会在测量后对 `MOBILE` 节点自动补足下限；桌面端按 `deviceType` 与实测 `scrollHeight` 创建并在高度变化超过 `resizeThreshold` 时触发 `canvas_resize`。

## 反向回流与评论

- **以 `etag` 为唯一真值源**：Stitch agent 回复“已修改”不代表文件写入完成，必须以 `file_list` 返回的 `etag` 变化为准。
- **不要直喂整份快照**：反向回流先跑 `sync-pull.mjs diff`，只把 `.stitch/cache/diff-<slug>.md` 里的 Token、文案与 DOM 骨架差异映射回 `localComponent`。
- **评论闭环顺序**：先改代码并本地验证构建，再抓图推送刷新画布，最后才 `comment_create` 回复并 `comment_resolve_thread`。
- **Node 版本要求**：`snapshot.ts` 直接由 Node 原生 TypeScript 剥离运行，要求 Node 22.6+（推荐 Node 24/26+）。
