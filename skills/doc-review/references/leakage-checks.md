# 探测与防误删参考

排查多文件文档或代码注释时，可以先用 `rg` 搜出疑似过程视角残留，再结合上下文逐条判断。扫描结果只能当线索，不能机械替换。对正文密集的文件（README、架构说明、模块头注释），扫完后仍要通读一遍。

## 常用探测命令

排除第三方目录、构建产物和 `.git`，加上 `--hidden` 覆盖隐藏目录里的文档：

```sh
# 悬空的会话/草稿引用与阶段代号（区分大小写）
rg -n --hidden '\(decision \d|\(audit [A-Z]\d|design §|plan §|design ledger|\bP-I\b|\bW\d\b|\bT\d\b|§\d' \
  <scope> --glob '!.git/**' --glob '!vendor/**' --glob '!node_modules/**'

# 英文 PR/提交视角、变更叙事、评审痕迹与含糊推脱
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

## 常见误报（核实后保留）

- 表示用途的 `used to`，例如 `the key used to sign requests`，不是过去时态。
- 运行时新旧对象切换，例如“旧连接排空后新连接接管”，说的是运行状态，不是代码历史。
- 本身在讲协作流程的文档里提到 PR，例如提交或合并说明，属于正文主题。
- 协议或路径里的版本号，例如 `/v1/chat` 或字段名，是稳定标识，不是草稿版本戳。
- 有真实归属的章节号，例如外部标准 `RFC 9110 §10.1.5` 或仓库里自带节号的已提交文档。
- 带实测数据的边界注释，例如“深度上限（实测：512 层约 0.15s，4096 层阻塞事件循环）”，“实测”说明这不是拍脑袋定的值，不能删。
- 决策记录里专门列出的“放弃方案”小节，这是决策文档的正常写法，不是评审流水账。

## 容易改坏的情况

1. 把待改事项改成了允许项。原文写“这些直连注册属于待迁移到插件槽的例外”，不能缩成“这些直连注册属于允许的例外”，删掉“待迁移”就改变了原意。
2. 把假设或计划写成了现状。删掉“规划中”或“若启用”会让读者以为功能已经上线。
3. 删掉数据来源。把“实测超时 3s”缩成“超时 3s”，就看不出是实测值还是估计值。
4. 误删还能查到的跟踪引用。README 里写明由 `#1470` 跟进的事项在当前仓库里可以定位，不要删。
