"""解析层：把磁盘上的文本变成结构化对象。

frontmatter   AGENTS.md / SKILL.md 的头部元数据
skillmd       SKILL.md 的语义（触发词、依赖、优先级）
agentsmd      AGENTS.md 的继承链与作用域
mcpspec       MCP 工具定义（tool schema）的裁剪与归一
"""

from __future__ import annotations
