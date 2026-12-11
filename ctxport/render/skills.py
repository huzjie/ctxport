"""技能索引渲染。

这是「两阶段加载」的第一阶段产物：只放 name + description + triggers + 成本。
一个 80 条的索引在 brief 档位下大约 1.5k~3k tokens，
而把这 80 个 skill 的正文全放进去是 15 万 tokens 量级——差两个数量级。

索引必须包含的三个字段（缺一个就会失效）：
  name/description   模型据此判断「要不要用」
  triggers           模型据此判断「这次任务算不算命中」
  location           模型知道「去哪个文件读正文」
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List

from ctxport.util import tokencount


def render_index(skills: Iterable[Any], detail: str = "brief",
                 base_path: str = "") -> str:
    rows: List[str] = []
    marks = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"

    for i, s in enumerate(skills):
        mark = marks[i] if i < len(marks) else "(%d)" % (i + 1)
        desc = tokencount.collapse_ws(getattr(s, "description", "") or "")
        if detail == "brief" and len(desc) > 200:
            desc = desc[:199].rstrip() + "…"

        trig = getattr(s, "triggers", []) or []
        if detail == "brief":
            trig = list(trig)[:6]

        line = "%s `%s` — %s" % (mark, getattr(s, "id", ""), desc or "(无描述)")
        if trig:
            line += "\n   触发: " + ", ".join(str(t) for t in trig)
        deps = getattr(s, "dependencies", []) or []
        if deps and detail != "brief":
            line += "\n   依赖: " + ", ".join(str(d) for d in deps)
        loc = getattr(s, "rel_path", "")
        if loc:
            line += "\n   位置: %s%s" % (base_path, loc)
        rows.append(line)

    if not rows:
        return "_（本次没有需要装载的技能）_\n"

    head = ("以下是当前工作区可用的技能索引。**先判断要不要用，再按需读取正文**，"
            "不要把索引当成已装载的内容。\n\n")
    return head + "\n\n".join(rows) + "\n"


def render_bodies(skills: Iterable[Any]) -> str:
    """full 模式：直接拼正文（预算紧张时慎用）。"""
    chunks: List[str] = []
    for s in skills:
        body = getattr(s, "body", "") or ""
        chunks.append("### %s\n\n%s" % (getattr(s, "id", ""), body.strip()))
    return "\n\n".join(chunks) + "\n" if chunks else ""


def index_cost(skills: Iterable[Any], detail: str = "brief") -> int:
    return tokencount.estimate(render_index(skills, detail))


def stats(skills: Iterable[Any]) -> Dict[str, Any]:
    items = list(skills)
    return {
        "count": len(items),
        "with_triggers": sum(1 for s in items if getattr(s, "triggers", None)),
        "always": sum(1 for s in items if getattr(s, "always_apply", False)),
        "with_deps": sum(1 for s in items if getattr(s, "dependencies", None)),
    }
