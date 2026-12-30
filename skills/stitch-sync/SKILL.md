---
name: stitch-sync
description: 在项目与 Google Stitch 之间双向同步开发 UI。把运行中的界面渲染态（页面、tab、弹窗、加载/故障态）抓为自包含 HTML 上传为画布节点；按 etag 与结构化 Diff 把 Stitch 侧设计改动与画布评论回流为源码改动，并对齐 DESIGN.md 与本地 Token。用户提到 Stitch 同步、上传或回流设计稿、处理 Stitch 评论或对齐设计系统时使用。
---

# Stitch 双向同步开发

`<skill-dir>` 为本 `SKILL.md` 所在目录。脚本默认以仓库根 `.stitch/` 存放项目数据，支持双 MCP 通道：

- **通道 A（默认，宿主原生 MCP）**：宿主暴露 `stitch__*` 工具时，脚本读写 `.stitch/cache/` 下的 JSON，由 Agent 调用原生工具，无需环境变量。
- **通道 B（直连 HTTP MCP）**：设置 `STITCH_MCP_URL`（可选 `STITCH_MCP_TOKEN` / `STITCH_MCP_HEADERS`）时由脚本直接收发。

## 初始化与三方状态检查

首次初始化：

```bash
node <skill-dir>/scripts/init.mjs --project-id <id>
```

同步前先检查基线 `etag`、远端 `etag` 与本地快照 hash。通道 A 先调 `stitch__file_list` 写入 `.stitch/cache/remote-files.json`：

```bash
node <skill-dir>/scripts/sync-pull.mjs status [--remote-files .stitch/cache/remote-files.json]
```

以 `file_list` 返回的 `etag` 为唯一真值源，不以 Stitch agent 回复“已修改”为准。

## 代码 → Stitch

1. 需要登录注入或跨域隔离时启动代理（`NO_AUTH=1` 匿名模式）：
   ```bash
   node <skill-dir>/scripts/dev-proxy.mjs
   ```
2. 抓取快照：
   ```bash
   node <skill-dir>/scripts/capture.mjs [slug...] [--force]
   ```
3. 先 `--dry-run` 预检布局；发现 `CONFLICT`（远端 `etag` 已变）时严禁 `--force` 覆盖，先走反向 Diff。
   - 通道 A：运行 `publish.mjs [slug...] [--design] [--remote-files .stitch/cache/remote-files.json]` 生成 `.stitch/cache/push-plan.json`，逐批调用 `stitch__file_save`、`stitch__canvas_add`（必须带 `requestId` 保证幂等，否则重复创建节点）与 `stitch__canvas_resize`，最后回写基线：
     ```bash
     node <skill-dir>/scripts/publish.mjs --record .stitch/cache/push-result.json
     ```
   - 通道 B：直接运行 `node <skill-dir>/scripts/publish.mjs [slug...] [--design]`。

修改 `slug` 会新建 `sourceUri` 并在画布留下旧节点，仅在确需新节点时重命名。

## Stitch → 代码

禁止把整份原始 HTML 直接塞进上下文硬看，先用本地 Diff 引擎去噪提炼 Token、文案与 DOM 骨架差异：

1. 按 `status` 输出的 `pathsToFetch` 调 `stitch__file_get` 写入 `.stitch/cache/remote-contents.json`，运行：
   ```bash
   node <skill-dir>/scripts/sync-pull.mjs diff [slug...] [--remote-files .stitch/cache/remote-contents.json]
   ```
2. 读取 `.stitch/cache/diff-<slug>.md`（新屏幕生成结构蓝图），按标出的 `localComponent` 与 `route` 修改源码。
3. 运行项目类型检查、测试与构建验证通过。
4. 刷新本地基线，避免下次重复报差异：
   ```bash
   node <skill-dir>/scripts/sync-pull.mjs ack [slug...] --from-remote-files .stitch/cache/remote-contents.json
   ```

## 评论驱动迭代

1. 拉取活跃评论（通道 A 先调 `stitch__comment_list_threads(filter: "ACTIVE")` 存为 `.stitch/cache/remote-comments.json`）：
   ```bash
   node <skill-dir>/scripts/sync-pull.mjs comments [--remote-comments .stitch/cache/remote-comments.json]
   ```
2. 按 `.stitch/cache/comments.md` 映射的 `slug` 与 `localComponent` 改代码并验证构建。
3. 重新抓图并推送对应 `slug`，确认画布已更新。
4. 先用 `stitch__comment_create` 回复改动说明，最后才调 `stitch__comment_resolve_thread(resolved: true)` 关闭线程。严禁未改代码或未重新推送就关闭评论。

## 设计系统对齐

- 审计 `DESIGN.md` 与本地 Token 偏移：`node <skill-dir>/scripts/tokens.mjs audit`
- 将 `DESIGN.md` 作为 `DESIGN_SYSTEM` 节点同步到画布时，推送附加 `--design`。

文件布局、配置契约与 `--record` 格式见 [references/workflow.md](references/workflow.md)。
