# 坑与判断依据

## 快照内容

- **canvas 位图丢失**：`<canvas>` 的内容不在 DOM 序列化结果里，直接抓取会得到空白。`snapshot.ts` 在序列化前把每个 canvas 替换为同尺寸 PNG `<img>`；依赖画布的拓扑图必须确认产物里有位图。
- **条件分支不可见**：空态、告警块、错误提示只有渲染时才出现在 DOM。评审这些界面必须在 surfaces 里用 `steps` 造出状态；快照里没有的类名不能拿来反推代码。
- **弹窗要确认真实打开**：`clickText` 未命中时继续执行会得到"没有弹窗的整页快照"。抓取脚本必须在 `NOTFOUND` 时失败退出，成功后检查产物是否含 `role="dialog"`。
- **加载态**：数据请求很快时抓不到骨架屏。用 `delayApi` 延迟接口，配 `waitUntil: "domcontentloaded"`，不要等 `networkidle0`。
- **接口失败态**：不要用请求拦截 abort，页面可能整页空白。`snapshot.ts` 用 `evaluateOnNewDocument` 覆写 `fetch`，放行认证接口，其余返回失败。

## 字体与资源

- 本地打包字体（`@fontsource` 等）会以 `@font-face` 和 WOFF2 data URI 进入快照，体积可达数 MB。上传前剥离 `@font-face`，再注入画布可访问的字体外链（config `fonts.googleFontsUrl`），Stitch 预览才能显示同一字体族。
- 外链字体只服务画布预览，不进入应用构建；应用仍随包加载本地字体。
- 图片一律转 data URI；跨域图片受 CORS 限制时会保留原 URL，画布预览可能缺图。

## 上传

- **503 与重试**：`file_save` 幂等，失败可退避重试；`canvas_add` 非幂等，失败后只能重跑该批 slug（已有节点会按 sourceUri 复用）。
- **etag 是唯一依据**：Stitch agent 回复"已修改"不代表写入成功，必须用 `file_list` 的 etag 变化确认。
- **sourceUri 复用**：节点按 sourceUri 匹配。改 slug 会生成新节点并在画布上留下旧节点；项目存储层通常不能删除文件，改名要谨慎。
- **分批上传**：一次性上传全部界面容易触发超时。按批上传，记录失败列表单独重跑。
- **局部上传不缩水**：只传部分 slug 时，metadata 要保留其余条目的旧基线，不能整表覆盖为空。
- **画布卡片高度**：新建节点前测量快照实际高度，否则卡片会裁切。移动端设备框有高度下限，短页面需要补足。

## MCP 访问

- Stitch MCP 与凭证由宿主配置，技能只读取宿主注入的 `STITCH_MCP_URL`，不写配置、不管理令牌。端点需暴露 Stitch 文件工具（`file_save`、`canvas_list`、`canvas_add`、`file_get`），工具名前缀由宿主决定，脚本按后缀解析。
- 长耗时工具调用（如让 Stitch agent 修改设计）容易超时。超时后不要盲目重试，改查 `conversation_list` / `conversation_list_messages`，并过滤旧消息。
- 拉取资产走 Stitch MCP 工具，不直接请求下载 URL。

## 仓库卫生

- 快照目录（`.stitch/designs/`）与本地凭据只留在本机。用项目的忽略规则或 `.git/info/exclude`，不要把 Stitch 相关内容提交进业务仓库。
- `metadata.json` 是基线，提交前确认 etag 与画布节点 ID 是最新的；只提交设计稿映射，不提交凭据。

## 通用化注意事项

- 技能脚本不带 `node_modules`：`snapshot.ts` 与 `publish.mjs` 通过 `depsRoot`（环境变量 `SNAPSHOT_DEPS_ROOT`）解析 puppeteer。monorepo 里把 `depsRoot` 指向前端子包；项目没装 puppeteer 时先安装，或运行 `init.mjs` 重新探测。
- 抓取脚本的 `steps` 依赖界面文案与数据状态。文案随语言或版本变化时，同步更新 surfaces，不要用模糊选择器掩盖失败。
- 项目级数据只放在 `.stitch/`：地址、端口、项目登录与依赖根由 `config.json` 提供，脚本里不出现项目专用默认值；MCP 端点与凭证由宿主提供，不进入项目配置。新增配置项时同步更新初始化脚本与示例。
