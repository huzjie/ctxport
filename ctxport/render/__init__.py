"""渲染层：把预算分配后的单元拼成最终上下文文本。

编排顺序固定为：
    header -> agents -> skills(index/full) -> tools -> files -> footer

「为什么 skills 在 tools 前面」不是审美问题：
模型读到「我要用某能力」时，紧接着就应该看到可用工具清单，
否则它会在两者之间插入自己的猜测（比如编一个不存在的工具名）。
"""

from __future__ import annotations
