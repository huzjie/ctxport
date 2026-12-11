"""编译层：workspace + config -> Compilation。

Compilation 是「一次编译的完整结果」：
  - 装载了哪些单元（BudgetItem）
  - 分配了多少预算、降级了几次
  - 门控结果
  - 最终文本与计划 JSON

它是**纯数据 + 可序列化**的。这一点很重要：
CI 里 `ctxport compile --check` 只生成 Compilation 不落盘，
线上 `ctxport gateway` 反复重编译同一份配置也不会读到不同结果。
"""

from __future__ import annotations
