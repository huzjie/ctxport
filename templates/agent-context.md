{{index}}
{{#layers.agents}}
---

## 规则（AGENTS.md 继承链）

{{layers.agents}}
{{/layers.agents}}

---

## 技能索引（两阶段加载 · 第一阶段）

当前有 {{skills.count}} 个技能可选。{{#skills.count_missing}}（无）{{/skills.count_missing}}

{{layers.skills}}

---

## 可用工具

{{layers.tools}}

{{#stats.has_degraded}}
---

## 降级记录

{{#stats.degraded}}
- `{{key}}` {{from}} → {{to}}（省 {{saved}} tokens）
{{/stats.degraded}}
{{/stats.has_degraded}}
