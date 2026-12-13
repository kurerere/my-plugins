---
name: stitch-sync
description: 在项目与 Google Stitch 之间双向同步开发 UI。把运行中的界面渲染态（页面、tab、弹窗、加载/故障态）抓为自包含 HTML 上传为画布节点；按 etag 与结构化 Diff 把 Stitch 侧设计改动与画布评论回流为源码改动，并对齐 DESIGN.md 与本地 Token。用户提到 Stitch 同步、上传或回流设计稿、处理 Stitch 评论或对齐设计系统时使用。
---

# Stitch 双向同步开发

把运行中的前端渲染态同步到 Stitch 画布，再把 Stitch 上的视觉改动、新增屏幕与评审评论精准回流为代码改动。脚本不绑定框架，支持现代 History/Hash 路由、多模式认证及**双 MCP 通道**。

> `<skill-dir>` 为本 `SKILL.md` 所在目录。

## 通道与边界

- **通道 A（默认，宿主原生 MCP 工具）**：当宿主向 Agent 暴露 `stitch__*` 工具（如 `stitch__file_list`、`stitch__file_get`、`stitch__file_save`、`stitch__canvas_add`、`stitch__comment_list_threads`）时，脚本输出/消费 `.stitch/cache/` 下的 JSON，由 Agent 调用原生工具执行，无需配置任何环境变量。
- **通道 B（直连 HTTP MCP）**：若宿主注入了 `STITCH_MCP_URL`（可选 `STITCH_MCP_TOKEN` / `STITCH_MCP_HEADERS`），脚本直接收发 MCP 请求。
- **项目数据布局**：全部放在仓库根 `.stitch/`（`config.json`、`surfaces.json`、`metadata.json`、`DESIGN.md`、`designs/`、`cache/`）。`config.json`、`designs/`、`cache/` 不入业务库。

## 初始化与状态检查

首次使用先初始化：

```bash
node <skill-dir>/scripts/init.mjs --project-id <id>
```

每次同步前先做三方状态检查（基线 `etag` vs 远端 `etag` vs 本地快照 hash），防止静默覆盖：

- 通道 A：先调 `stitch__file_list` 将返回写入 `.stitch/cache/remote-files.json`，再跑 `status`；
- 通道 B：直接跑 `status`：

```bash
node <skill-dir>/scripts/sync-pull.mjs status [--remote-files .stitch/cache/remote-files.json]
```

## 代码 → Stitch（推送渲染态）

1. **按需起开发代理**（仅当页面需登录注入或跨域隔离时，支持 `cookie` / `bearer` / `storage` 与 WebSocket HMR）：
   ```bash
   node <skill-dir>/scripts/dev-proxy.mjs
   NO_AUTH=1 node <skill-dir>/scripts/dev-proxy.mjs
   ```
2. **抓取快照**（默认开启 `--inline-canvas`，失败输出完整 stderr 诊断）：
   ```bash
   node <skill-dir>/scripts/capture.mjs [slug...] [--force]
   ```
3. **生成推送计划 / 直接上传**：
   - 先用 `--dry-run` 预检布局；发现 `CONFLICT`（远端 `etag` 已变）时禁止直接 `--force` 覆盖，必须先走反向 Diff。
   - **通道 A**：`node <skill-dir>/scripts/publish.mjs [slug...] [--design] [--remote-files .stitch/cache/remote-files.json]` 生成 `.stitch/cache/push-plan.json`；Agent 逐批调用 `stitch__file_save`、`stitch__canvas_add`（带 `requestId` 幂等）、`stitch__canvas_resize`（自动 reflow），再把结果写入 `--record` 刷新 `metadata.json` 与 `.stitch/cache/baselines/`：
     ```bash
     node <skill-dir>/scripts/publish.mjs --record .stitch/cache/push-result.json
     ```
   - **通道 B**：直接执行 `node <skill-dir>/scripts/publish.mjs [slug...] [--design]`。

## Stitch → 代码（结构化 Diff 回流）

**禁止把 300KB 原始快照 HTML 直接塞进上下文硬看**，先用本地 Diff 引擎剥离 base64 图片与 `@font-face` 噪声，提炼 Token、文案、DOM 骨架与资产变更：

1. 按 `status` 输出的 `pathsToFetch` 调用 `stitch__file_get`（写入 `.stitch/cache/remote-contents.json`），再运行：
   ```bash
   node <skill-dir>/scripts/sync-pull.mjs diff [slug...] [--remote-files .stitch/cache/remote-contents.json]
   ```
2. 读取生成的 `.stitch/cache/diff-<slug>.md`（新屏幕会自动输出结构蓝图），按其中标出的 `localComponent` 与 `route` 定位源码，遵循项目现有组件体系修改代码。
3. 运行项目类型检查、测试与构建验证通过。
4. 刷新本地基线，避免下次重复报差异；代码重抓如有微调再推送回 Stitch：
   ```bash
   node <skill-dir>/scripts/sync-pull.mjs ack [slug...] --from-remote-files .stitch/cache/remote-contents.json
   ```

## 评论驱动迭代

1. 拉取活跃评论（通道 A 先调 `stitch__comment_list_threads(filter: "ACTIVE")` 存为 `.stitch/cache/remote-comments.json`）：
   ```bash
   node <skill-dir>/scripts/sync-pull.mjs comments [--remote-comments .stitch/cache/remote-comments.json]
   ```
2. 根据 `.stitch/cache/comments.md` 映射出的 `slug` 与 `localComponent` 修改代码并验证构建。
3. 重新抓取并推送对应 `slug`，确认 Stitch 画布已呈现修复后界面。
4. 先用 `stitch__comment_create` 在原线程回复改动说明，最后才调用 `stitch__comment_resolve_thread(resolved: true)` 关闭线程。**严禁未改代码或未重新推送就关闭评论。**

## 设计系统与 Token 对齐

- 审计 `DESIGN.md` 与本地 CSS 变量 / Tailwind 配置的偏移：
  ```bash
  node <skill-dir>/scripts/tokens.mjs audit
  ```
- 将 `DESIGN.md` 作为 `DESIGN_SYSTEM` 节点双向同步到画布时，推送阶段附加 `--design`。

更多配置契约、JSON 格式与常见问题见 [references/workflow.md](references/workflow.md) 与 [references/pitfalls.md](references/pitfalls.md)。
