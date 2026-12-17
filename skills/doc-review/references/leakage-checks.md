# 探测与防误杀参考

审校多文件文档或代码注释时，可先用探测命令快速定位疑似会话/过程视角残留，再结合上下文人工判定。任何命中都必须语义核实，不能机械替换；对于高密度正文（README、架构说明、模块文档注释），除正则扫描外仍需通读一遍。

## 常用探测命令

默认排除常见第三方目录、构建产物与自身目录，并带上 `--hidden` 以覆盖隐藏文档目录：

```sh
# 悬空会话/草稿引用与阶段代号（区分大小写）
rg -n --hidden '\(decision \d|\(audit [A-Z]\d|design §|plan §|design ledger|\bP-I\b|\bW\d\b|\bT\d\b|§\d' \
  <scope> --glob '!.git/**' --glob '!vendor/**' --glob '!node_modules/**'

# 英文 PR/提交栈、变更叙事、评审痕迹与含糊推脱
rg -n --hidden -i '\bthis PR\b|\bthis branch\b|\bthis stack\b|\blater PRs?\b|\bprevious commits?\b|\bthis commit\b' \
  <scope> --glob '!.git/**' --glob '!vendor/**' --glob '!node_modules/**'
rg -n --hidden -i '\bused to\b|\bno longer\b|\bpreviously\b|\bthe old\b|\bwas renamed\b|\bwas moved\b|\bfor now\b' \
  <scope> --glob '!.git/**' --glob '!vendor/**' --glob '!node_modules/**'
rg -n --hidden -i 'rejected in review|review round|reviewer|probably |should be enough|should suffice|is safe --|is safe —' \
  <scope> --glob '!.git/**' --glob '!vendor/**' --glob '!node_modules/**'

# 中文变更叙事、评审痕迹与未译碎片
rg -n --hidden '评审|上一?轮|本 PR|本次改动|旧版|老的|不再|以前|遗留|暂时够用|设计稿' \
  <scope> --glob '!.git/**' --glob '!vendor/**' --glob '!node_modules/**'
```

## 常见误杀家族（确认属实则保留）

- 工具义 `used to`：例如 `the key used to sign requests` 表示用途，不是过去时态。
- 运行时生命周期的新旧对象：例如“旧连接排空后新连接接管”描述运行态交接，不是仓库历史。
- 流程规范文档本身讨论 PR：PR 模板或协作指南里写“本 PR 应包含…”属于主题本身，而非站在某次 PR 视角描述代码。
- 协议或路径中的版本标识：例如 `/v1/chat` 或线协议字段名是稳定标识符，不是草稿版本戳。
- 有明确归属的章节引用：外部标准（如 `RFC 9110 §10.1.5`）或仓库内已提交且自带节号的文档可保留引用。
- 带实测依据的边界注释：例如“深度上限（实测：512 层约 0.15s，4096 层阻塞事件循环）”，实测二字标明数据来源，不应删除。
- 决策记录中的备选方案对比：ADR 或方案文档里专门列出的“否决方案”属于正文体裁，不是评审流水账。

## 典型过度纠偏陷阱

1. 反转情态（把待改义务写成背书）：原文“这些直连注册属于待迁移至插件槽的例外”，误改“这些直连注册属于允许的例外”。改写不能丢失“待迁移”义务。
2. 抬升状态（把假设或计划写成现状）：删去“规划中/若启用”导致读者误以为功能已上线。
3. 丢失证据来源：把“实测超时 3s”缩成“超时 3s”，掩盖了实测值与设计估计的差别。
4. 误删可解析的跟踪引用：把 README 中指向真实 Issue 的 `#1470` 删掉；Issue 编号在 `HEAD` 可解析，属于合法的后续跟踪入口。
