"""发现层：把 workspace 的形态摸清楚。

scanner    遍历目录，收集 AGENTS.md / SKILL.md / mcp.json
manifest   从清单文件（ctxport.manifest.json）读显式声明
workspace   把扫描结果收敛成一个 Workspace 对象
"""

from __future__ import annotations
