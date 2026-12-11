"""一致性检查：把「模型读到的」和「配置声明的」对齐。

这是 lint 之外的第二道关，回答三个运维最常问的问题：

  1. 索引里提到的技能，正文路径都存在吗？
     （不存在 = 模型按图索骥但扑空，会自己编步骤）
  2. required 里声明的参数，是不是都在 properties 里？
     （不在 = 模型传一个不存在的参数，工具端 400）
  3. 渲染后的上下文里有没有残留的 `{{...}}`？
     （有 = 模板变量没注入，模型会看到字面花括号）
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List

from ctxport.util import paths

_RESIDUAL = re.compile(r"\{\{\s*[#/^]?\s*[A-Za-z_][A-Za-z0-9_.]*\s*[^}]*\}\}")
_FENCE = re.compile(r"^(```|~~~)", re.MULTILINE)


def residual_placeholders(text: str) -> List[str]:
    """找出上下文里残留的模板表达式。"""
    return sorted({m.group(0) for m in _RESIDUAL.finditer(text)})


def unbalanced_fences(text: str) -> bool:
    """代码围栏配平检查。

    围栏数量是奇数说明某处没闭合，模型会把后面所有内容当成代码，
    于是它「不执行」而是「继续补全代码」。
    """
    marks = [m.group(1) for m in _FENCE.finditer(text)]
    return len(marks) % 2 != 0


def skill_paths_exist(root: str, skills: List[Any]) -> List[str]:
    problems = []
    for s in skills:
        rel = getattr(s, "rel_path", "")
        if rel and not os.path.isfile(os.path.join(root, rel)):
            problems.append("技能 %s 的路径不存在: %s"
                            % (getattr(s, "id", "?"), rel))
        for f in getattr(s, "files", []) or []:
            if not os.path.isfile(os.path.join(root, f)):
                problems.append("技能 %s 引用的文件不存在: %s"
                                % (getattr(s, "id", "?"), f))
    return problems


def tool_required_ok(tools: List[Any]) -> List[str]:
    problems = []
    for t in tools:
        props = getattr(t, "properties", {}) or {}
        for r in getattr(t, "required", []) or []:
            if r not in props:
                problems.append("工具 %s 的 required 含未定义属性 %r"
                                % (getattr(t, "name", "?"), r))
    return problems


def budget_sanity(used: int, available: int) -> List[str]:
    problems = []
    if used > available:
        problems.append("预算溢出 %d tokens（已用 %d / 可用 %d）"
                        % (used - available, used, available))
    elif available > 0 and used > available * 0.98:
        problems.append("预算利用率 %.1f%%，已贴近上限，建议留 10%% 余量"
                        % (100.0 * used / available))
    return problems


def check_all(root: str, plan: Dict[str, Any],
              skills: List[Any], tools: List[Any],
              context: str) -> List[str]:
    """汇总全部一致性检查。"""
    out: List[str] = []
    out.extend(skill_paths_exist(root, skills))
    out.extend(tool_required_ok(tools))

    for p in residual_placeholders(context):
        out.append("上下文里残留模板表达式: %s" % p)
    if unbalanced_fences(context):
        out.append("上下文里代码围栏未配平（模型会误判为仍在代码块内）")

    budget = plan.get("budget") or {}
    out.extend(budget_sanity(int(budget.get("used") or 0),
                             int(budget.get("available") or 0)))
    return out


def check_paths_under_rules(root: str, rules: List[str],
                            files: List[str]) -> Dict[str, List[str]]:
    """「规则声明作用于 src/，但 src/ 下没有任何 AGENTS.md」这类空转检查。"""
    from ctxport.util import globre

    empty: List[str] = []
    for pat in rules:
        if not any(globre.matches(pat, f) for f in files):
            empty.append(pat)
    return {"empty_scopes": empty}
