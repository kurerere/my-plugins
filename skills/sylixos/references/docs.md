# 文档查询：AcoHub 优先，本地回退

在线优先使用当前环境的 AcoHub MCP（`list_knowledge_bases`、`search_knowledge_base`，实际工具前缀因宿主而异，如 `mcp__acohub__*`）。离线、在线未覆盖或需查特定历史版本时回退本地手册。

## 在线检索（AcoHub MCP）

1. 先无参调用 `list_knowledge_bases` 获取可见库列表（本任务内可复用；**不要传调用者 `user_id`**）。
2. 调用 `search_knowledge_base` 时优先传 `knowledge_base_name`（`top_k` 取 `3`–`5`），关键词带产品名与完整接口/命令；**仅在持有真实 16 位十六进制 ID 时传 `knowledge_ids`**。
3. `score` 仅作排序参考，不代表适用性；须核对正文的版本、语言绑定与材料类型（区分正式手册、故障案例与培训材料）。仅引用真实返回的文档、章节与 URL，不凭文件名猜路径。

名称不直观的知识库对应关系（以 `list_knowledge_bases` 实际返回为准）：

| 主题 | 优先检索的知识库 |
| --- | --- |
| ECS、ECSM、ECMP | `任务关键型云原生` |
| RealEvo-IDE / Stream / Blocks | `RealEvo系列开发工具` |
| Armory 与云枢 | `AcoHub` |
| 产品故障案例 | `翼辉故障排查案例` |
| JSRE | 先查 SylixOS / 开发工具库，未命中精确 API 时回退本地 JSRE |

## 本地离线资料（`<DATA_ROOT>`）

`<DATA_ROOT>` 为 `AGENTS_SKILL_DATA_DIR`（默认 `~/.agents/skill-data`）。先确认目录存在，用对应 `sitemap.md` 或 `rg` 只读相关章节：

| 问题 | 首选目录 | 旧目录回退（首选不存在时） |
| --- | --- | --- |
| SylixOS 编程、内核 API 与 Shell 命令 | `<DATA_ROOT>/sylixos-usage/programming` | `<DATA_ROOT>/sylixos-docs/references` |
| SylixOS 系统配置、文件系统、磁盘与网络 | `<DATA_ROOT>/sylixos-usage/system` | `<DATA_ROOT>/sylixos-sysusage/references` |
| ECS 容器、镜像、网络与隔离 | `<DATA_ROOT>/ecs-docs/references` | 无 |
| JSRE 接口与示例 | `<DATA_ROOT>/jsre-api/references` | 无 |
| VSOA 服务、RPC、发布订阅与语言 API | `<DATA_ROOT>/vsoa-docs/references` | 无 |
| Armory 使用、配置、包管理与 API | `<DATA_ROOT>/armory-usage/references` | `<DATA_ROOT>/armory-docs/references` |

- JSRE 资料混有 EdgerOS 等内容，接口归属以当前运行环境为准；不将手册内容批量复制进技能仓库。
