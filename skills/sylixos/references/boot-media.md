# SD 启动盘与 FAT32 启动失败排查

目标侧操作见 [board.md](board.md)。

## 失败阶段与核心机理

- SPL/FIT 哈希通过仅证明镜像校验通过，仍需核对加载位置与后续执行。
- `reading <file>` 后报 `Invalid FAT entry` 且读出字节不足时，比对 `"bytes read"`、文件大小与镜像内容。
- **`fsck` 通过不代表 bootloader 可读**：FAT32 表项低 28 位为簇链、高 4 位为保留位；部分简化版 bootloader 按 32 位整值校验，高 4 位非零即报 `Invalid FAT entry` 并截断读取，同时须查多副本差异与低 28 位误写。

## 取证与修复（`fat_check.py`）

先备份启动文件（记 SHA-256）并只读导出分区原始镜像，修复副本须基于本次现场镜像生成：

```bash
python3 <SKILL_DIR>/scripts/fat_check.py check <分区镜像> --path /<启动文件> [--offset <分区字节偏移>]
python3 <SKILL_DIR>/scripts/fat_check.py fix <分区镜像> <新镜像> [--offset <分区字节偏移>]
```

- `check` 退出码：`0` 无异常，`1` 发现异常（保留位非零、副本差异、32 位截断簇与按掩码重建的 SHA-256），`2` 输入/解析失败。
- 脚本不适用时手工解析 BPB，检查非法空闲值（`<= 1`）、结束标记（`>= 0x0ffffff8`）、保留位非零与副本差异，换算断点簇偏移比对 `"bytes read"`；离线清掩码重建哈希一致即证明低 28 位完好。
- 写回前对 `<新镜像>` 再跑 `check`；重格式化/原厂工具重制须先完整备份并校验启动文件；写盘正常卸载断电后重抓 FAT 区复验。本流程仅修启动分区 FAT 表，板载/厂商写入工具可能再次写入脏保留位。
