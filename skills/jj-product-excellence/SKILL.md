---
name: jj-product-excellence
description: 显式调用时按 Product Excellence 框架（Focused Utility、Simple Design、Crafted Execution）审计 UX 质量，或归类并提出产品体验改进方案。
disable-model-invocation: true
---

# 产品卓越度（Product Excellence）审计

按三大支柱与九项子原则评估 UX 质量，整体质量可不强行绑定单一量化指标。

## 三大支柱与九项子原则

1. **Focused Utility**（聚焦实用，主责：PM / 产品策略）
   - **Targeted**（精准聚焦）：解决目标用户画像的明确问题。
   - **Essential**（精简必要）：只保留必需功能，无膨胀与干扰。
   - **Extraordinary**（核心出众）：在主工作流核心优势上形成差异化体验。
2. **Simple Design**（简洁设计，主责：UX / 交互设计）
   - **Intuitive**（直觉易用）：首次使用无需培训或翻文档即可完成核心任务。
   - **Harmonious**（和谐一致）：全应用保持一致的交互模式、组件与视觉风格。
   - **Respectful**（尊重用户）：保护时间/注意力/隐私，用直白语言避免内部术语、暗黑模式与无谓打断。
3. **Crafted Execution**（精工实现，主责：研发 / 技术质量）
   - **Robust**（稳健可靠）：边界场景可靠快速，有清晰错误提示与恢复路径。
   - **Refined**（细节精致）：微交互、对齐、过渡、骨架屏与空状态自然无抖动。
   - **Beautiful**（视觉美观）：视觉设计与排版整洁协调。

## 输出规则

- 每条洞察显式标注 `Pillar Name -> Sub-Principle Name`（如 `Crafted Execution -> Robust`）。
- 使用建设性表述（切入点而非单纯缺陷清单），并落到具体组件、设计 Token、文案或错误处理改动。
