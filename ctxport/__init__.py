"""ctxport —— 可移植智能体上下文的编译与装载器。

把散落在仓库里的 AGENTS.md / SKILL.md / MCP tool schema 编成一份
**可预算、可校验、可复现** 的上下文装载计划（Context Plan）。

核心主张：
    上下文不是「拼字符串」，是「按预算分配 + 按依赖装载 + 按能力门控」。

公开 API 尽量少，其余走子模块：
    compile_workspace(root, budget) -> Compilation
    load_plan(compilation, selection) -> LoadPlan
"""

from ctxport.version import __version__, BUILD_ID

__all__ = ["__version__", "BUILD_ID"]
