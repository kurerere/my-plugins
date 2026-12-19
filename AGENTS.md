# 编写与维护技能

- 默认强模型已具备通用能力，只写模型不知道的领域事实、易错增量与关键边界，不写通用常识。
- 同一事实只在一处维护；复杂技能拆为轻入口 `SKILL.md` 与一层深 `references/` 按需加载，重复且易错的机械操作收拢到 `scripts/`。
- 所有触发场景与排除边界写在 frontmatter `description` 中（正文触发后才加载）；优先祈使句并说明理由，少堆死板禁令。
- 每项技能须可独立安装，不引用其他技能目录，技能目录内不放给人类看的 `README.md`、`CHANGELOG.md` 等多余文件。
- 新建或大改技能时，用真实任务做修改前后对照，结合执行轨迹删掉无效或误导步骤，并用边界样例核对 `description` 触发准确性。

# 分发与验证

- 调试与修改只在本仓库进行，不改 Magpie 管理的本地技能原件；验证通过推送后再同步。
- 校验命令：`python -X utf8 -B scripts/validate.py`
- 脚本或测试变更时运行：`python -X utf8 -B -m unittest discover -s scripts/tests`（纯文案改动不写匹配措辞的测试）。
