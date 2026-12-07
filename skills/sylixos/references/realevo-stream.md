# RealEvo-Stream

先确认当前工作空间、工程、设备与授权操作范围；优先使用当前环境已连接的工具读取真实状态，不以示例工程替代目标，也不猜测工具名称。

无已连接工具时，使用本机外部适配器（不随本技能分发）：

```text
python3 <DATA_ROOT>/realevo-stream/scripts/cli.py --help
```

- 子命令与参数以 `--help` 和 `<DATA_ROOT>/realevo-stream/reference.md` 为准；IDE、适配器或 CLI 缺失时如实报告缺少环境，不自行安装 SDK 或借用其他项目工具链。
- 创建工程、修改设备配置、构建与部署须在任务授权范围内，遵循项目构建入口、目标与产物路径约定，不持久化凭据。
- 目标传输与命令见 [board.md](board.md)，远程调试见 [gdb.md](gdb.md)；上传仅覆盖传输阶段，运行结论按工具返回码、输出、产物与目标实测判定。
