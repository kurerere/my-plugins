# RealEvo-Stream

先确认当前工作空间、工程、设备与授权操作范围；优先使用当前环境已连接的工具读取真实状态，不以示例工程替代目标，不猜测工具名。

无已连接工具时，使用本机外部适配器（不随本技能分发）：

```text
python3 <DATA_ROOT>/realevo-stream/scripts/cli.py --help
```

- 子命令与参数以 `--help` 和 `<DATA_ROOT>/realevo-stream/reference.md` 为准；IDE、适配器或 CLI 缺失时如实报告，不借用其他项目工具链，不持久化凭据。
- 目标传输与命令见 [board.md](board.md)，远程调试见 [gdb.md](gdb.md)。
