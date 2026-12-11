"""索引层：把 workspace 编成「可装载的条目图谱」。

三件事：
  dependency   做依赖图、拓扑序、环检测（有限深度、显式报错）
  capability   能力门控：谁需要什么，谁能提供，缺了怎么办
  planner      按「触发词 + 依赖闭包 + 优先级 + 预算」挑出要装载的集合

这一层的产物是 LoadSelection —— 一份「装什么、装多少、为什么装」的决策单，
不改内容、不做渲染，纯粹是决策。这样才能单测。
"""

from __future__ import annotations
