"""编译器主流程。

    1. 建 Workspace（扫描 + 解析）
    2. 规划 Selection（触发 + 依赖 + 冲突 + 排序）
    3. 能力门控 Gate
    4. 渲染各层 -> BudgetItem
    5. 预算分配（可能降级，降级后重渲染对应层）
    6. 骨架渲染 -> 最终文本
    7. 产出计划 JSON

第 5 步的「降级后重渲染」是必须的：对 `skills` 层降级意味着从 index 档位
改成 name_only 档位，而不是截断一段已经渲染好的文本。
把降级作用在**渲染之前**，才能真正控制结构。
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from ctxport.budget import allocator
from ctxport.config import schema as cfg_schema
from ctxport.discovery import workspace as ws_mod
from ctxport.errors import CtxportError, RenderError
from ctxport.index import capability, planner
from ctxport.parser import mcpspec
from ctxport.render import files as files_render
from ctxport.render import skills as skills_render
from ctxport.render import template_render
from ctxport.render import tools as tools_render
from ctxport.util import hashing, jsonx, paths, tokencount
from ctxport.version import BUILD_ID, SCHEMA_VERSION, __version__


class Compilation:
    def __init__(self) -> None:
        self.workspace: Optional[ws_mod.Workspace] = None
        self.selection: Optional[planner.Selection] = None
        self.gate: Optional[capability.GateResult] = None
        self.allocation: Optional[allocator.Allocation] = None
        self.items: List[allocator.BudgetItem] = []
        self.context: str = ""
        self.plan: Dict[str, Any] = {}
        self.warnings: List[str] = []
        self.costs: Dict[str, int] = {}
        self.tool_detail = "brief"

    @property
    def ok(self) -> bool:
        return bool(self.context) and (self.gate is None or self.gate.ok)

    def to_dict(self) -> Dict[str, Any]:
        return self.plan


def compile_ws(ws: ws_mod.Workspace, cfg: Dict[str, Any],
               query: str = "", profile: str = "",
               forced: Optional[List[str]] = None,
               excluded: Optional[List[str]] = None,
               files: Optional[List[str]] = None,
               max_items: Optional[int] = None) -> Compilation:
    comp = Compilation()
    comp.workspace = ws
    root = ws.root
    comp.tool_detail = str((cfg.get("tools") or {}).get("detail", "brief"))
    comp.warnings.extend(ws.errors)
    comp.warnings.extend(ws.warnings)

    if ws.errors:
        # 解析错误不阻断编译，但必须显式带进计划——否则用户不知道少了什么
        comp.warnings.append("有 %d 个文件解析失败，相关内容未装载" % len(ws.errors))

    # ---- 2. 规划 --------------------------------------------------------
    sel = planner.plan(ws.skills, cfg, query=query, forced=forced,
                       excluded=excluded, max_items=max_items)
    comp.selection = sel

    # ---- 3. 门控 --------------------------------------------------------
    policy = capability.policy_from_config(cfg)
    provided_caps = set(ws.provided_capabilities().keys())
    provided_tools = {t.name for t in ws.tools}
    gate = capability.gate(sel.items, provided_caps, provided_tools, policy)
    comp.gate = gate

    if not gate.ok:
        comp.warnings.extend(gate.blocked)
        comp.context = ""
        comp.plan = _plan_dict(comp, cfg, query, profile, root, usable={})
        return comp
    if gate.degraded:
        comp.warnings.extend(gate.degraded)

    # ---- 4. 渲染各层 -> BudgetItem --------------------------------------
    agents_cfg = cfg.get("agents") or {}
    include_body = bool(agents_cfg.get("include_body", True))
    base_path = "" if (cfg.get("output") or {}).get("include_header") else ""

    agents_docs = _agents_for_cwd(ws, cfg)
    agents_text = (tools_render.render_rules(agents_docs, include_body, base_path)
                   if include_body else
                   tools_render.render_chain_summary(agents_docs, base_path))

    skill_items = _skill_items(sel.items, cfg)
    tool_items = _tool_items(ws, cfg, base_path)
    file_items = _file_items(root, cfg, files)

    comp.items = []
    if agents_text.strip():
        comp.items.append(allocator.BudgetItem(
            "agents", "agents", agents_text, priority=0, optional=False))
    comp.items.extend(skill_items)
    comp.items.extend(tool_items)
    comp.items.extend(file_items)

    # ---- 5. 预算 --------------------------------------------------------
    alloc = allocator.allocate(comp.items, cfg)
    comp.allocation = alloc
    comp.warnings.extend(alloc.warnings)

    # 降级后再整体重排：因为某些层被压成 head，需要重新拼
    skills_text = "\n".join(i.text for i in skill_items if i.text.strip())
    tools_text = "\n".join(i.text for i in tool_items if i.text.strip())
    files_text = "\n".join(i.text for i in file_items if i.text.strip())
    agents_text_final = "\n".join(i.text for i in comp.items
                                  if i.kind == "agents" and i.text.strip())

    degraded = [{"key": a["key"], "from": a["from"], "to": a["to"],
                 "saved": a["saved"]} for a in alloc.actions]

    # ---- 6. 骨架 --------------------------------------------------------
    layers_cfg = cfg.get("layers") or ["agents", "skills", "tools", "files"]
    parts: Dict[str, Any] = {
        "agents": agents_text_final if "agents" in layers_cfg else "",
        "skills": skills_text if "skills" in layers_cfg else "",
        "tools": tools_text if "tools" in layers_cfg else "",
        "files": files_text if "files" in layers_cfg else "",
        "budget": {
            "total": alloc.budget,
            "reserved": alloc.reserved,
            "available": alloc.available,
            "used": alloc.used,
            "headroom": alloc.headroom,
            "strategy": alloc.strategy,
        },
        "workspace": {"root": root, "cwd": ws.cwd,
                      "fingerprint": ws.fingerprint},
        "capabilities": {"provided": sorted(provided_caps),
                         "missing": sorted(c for c in provided_caps
                                           if not provided_caps)},
        "gate": gate.to_dict(),
        "degraded": degraded,
        "warnings": comp.warnings,
        "meta": {"version": __version__, "build": BUILD_ID},
        "version": __version__,
        "profile": profile,
        "index": _index_header(cfg, ws, sel, alloc, degraded),
        "chain": _chain_rows(agents_docs),
        "rules": agents_docs_merged(agents_docs),
    }

    stats = {
        "skills": skills_render.stats(sel.items),
        "tools": {"count": len(ws.tools),
                  "detail": comp.tool_detail},
        "files": files_render.summarize(
            [{"size": 0, "binary": False, "truncated": False}
             for _ in file_items]),
        "agents": {"docs": len(agents_docs)},
    }
    stats["files"] = _file_stats(root, cfg, files)

    try:
        comp.context = template_render.render(root, cfg, parts, stats)
    except RenderError as exc:
        comp.warnings.append(str(exc))
        comp.context = ""
        comp.plan = _plan_dict(comp, cfg, query, profile, root, usable={})
        return comp

    comp.costs = template_render.cost_estimate(parts, stats)
    actual = tokencount.estimate(comp.context)
    comp.costs["final"] = actual

    # 渲染后的实际值可能与预估有偏差（模板里的固定文案不参与预算），
    # 超出 hard_cap 时明确告警，而不是静默放行
    cap_ratio = float((cfg.get("budget") or {}).get("hard_cap_ratio", 0.98))
    cap = int(alloc.budget * cap_ratio)
    if actual > cap:
        comp.warnings.append(
            "最终文本 %d tokens 超过硬上限 %d（含模板固定文案），"
            "建议调大 budget.total 或精简模板" % (actual, cap))

    comp.plan = _plan_dict(comp, cfg, query, profile, root, usable=comp.costs)
    return comp


# ---------------------------------------------------------------------------
# 层构造
# ---------------------------------------------------------------------------

def _agents_for_cwd(ws: ws_mod.Workspace, cfg: Dict[str, Any]):
    depth = int((cfg.get("agents") or {}).get("max_depth", 6))
    docs = [d for d in ws.agents
            if d.depth <= depth and d.applies_to(ws.cwd)]
    if not (cfg.get("agents") or {}).get("inherit", True):
        docs = [d for d in docs if d.depth == max((x.depth for x in docs),
                                                  default=0)]
    return docs


def _skill_items(selected, cfg: Dict[str, Any]) -> List[allocator.BudgetItem]:
    sk = cfg.get("skills") or {}
    mode = sk.get("mode", "index")
    detail = sk.get("index_detail", "brief")
    out: List[allocator.BudgetItem] = []

    if mode == "full":
        for s in selected:
            body = getattr(s, "body", "") or ""
            text = "### %s\n\n%s\n" % (getattr(s, "id"), body.strip())
            item = allocator.BudgetItem(
                "skill:%s" % getattr(s, "id"), "skills", text,
                priority=getattr(s, "priority", 100),
                optional=not getattr(s, "always_apply", False))
            item.stats["description"] = getattr(s, "description", "")
            out.append(item)
        return out

    # index 模式：整体一个单元。这样降级是「整层换档」而不是「砍掉后半截技能」
    text = skills_render.render_index(selected, detail)
    item = allocator.BudgetItem("skills:index", "skills", text,
                                priority=50, optional=True)
    item.stats["description"] = "技能索引"
    item.stats["detail"] = detail
    # 只存 id，不存对象：item.to_dict() 要能被 json 序列化
    item.stats["skill_ids"] = [getattr(s, "id") for s in selected]
    out.append(item)
    return out


def _tool_items(ws: ws_mod.Workspace, cfg: Dict[str, Any],
                base_path: str) -> List[allocator.BudgetItem]:
    t = cfg.get("tools") or {}
    detail = t.get("detail", "brief")
    include = t.get("include") or ["*"]
    exclude = t.get("exclude") or []
    max_tools = int(t.get("max_tools", 40))

    from ctxport.util import globre

    picked = []
    for tool in ws.tools:
        if not globre.apply_rules(list(include), tool.name, initial=False):
            continue
        if exclude and globre.any_match(exclude, tool.name):
            continue
        picked.append(tool)

    if t.get("dedupe", True):
        picked = mcpspec.dedupe(picked)

    picked = sorted(picked, key=lambda x: (x.server, x.name))[:max_tools]
    if not picked:
        return []

    text = tools_render.render_tools(picked, detail, base_path)
    item = allocator.BudgetItem("tools:list", "tools", text,
                                priority=60, optional=True)
    item.stats["description"] = "工具清单"
    item.stats["detail"] = detail
    return [item]


def _file_items(root: str, cfg: Dict[str, Any],
                files: Optional[List[str]]) -> List[allocator.BudgetItem]:
    if not files:
        return []
    ws_cfg = cfg.get("workspace") or {}
    max_bytes = int(ws_cfg.get("max_file_bytes", 262144))
    out: List[allocator.BudgetItem] = []
    for rel in files:
        try:
            data = files_render.load(root, rel, max_bytes)
        except CtxportError:
            continue
        text = files_render.render_inline(data, "")
        item = allocator.BudgetItem("file:%s" % data["path"], "files", text,
                                    priority=120, optional=True)
        item.stats["description"] = data["path"]
        out.append(item)
    return out


def _file_stats(root: str, cfg: Dict[str, Any],
                files: Optional[List[str]]) -> Dict[str, Any]:
    if not files:
        return {"count": 0, "skipped_binary": 0, "truncated": 0, "bytes": 0}
    max_bytes = int((cfg.get("workspace") or {}).get("max_file_bytes", 262144))
    loaded = []
    for rel in files:
        try:
            loaded.append(files_render.load(root, rel, max_bytes))
        except CtxportError:
            continue
    return files_render.summarize(loaded)


# ---------------------------------------------------------------------------
# 计划文件
# ---------------------------------------------------------------------------

def _index_header(cfg: Dict[str, Any], ws: ws_mod.Workspace,
                  sel: planner.Selection, alloc: allocator.Allocation,
                  degraded: List[Dict[str, Any]]) -> str:
    """上下文开头的「说明书」。

    为什么不省：模型看到一段 600 行的上下文时，需要一句
    「这是什么、按什么顺序读、哪些是索引不是内容」的元信息，
    否则它会把索引当正文、把规则当建议。
    """
    lines = [
        "# 上下文装载说明",
        "",
        "- 版本: ctxport %s (%s)" % (__version__, BUILD_ID),
        "- 工作区: `%s`  工作目录: `%s`" % (ws.root, ws.cwd or "."),
        "- 预算: 可用 %d tokens，已用 %d，余量 %d（策略 %s）"
        % (alloc.available, alloc.used, alloc.headroom, alloc.strategy),
        "- 装载顺序: %s" % " → ".join(cfg.get("layers") or []),
    ]
    if sel.items:
        lines.append("- 技能: %d 个（%d 个常驻）"
                     % (len(sel.items),
                        sum(1 for s in sel.items
                            if getattr(s, "always_apply", False))))
    if degraded:
        lines.append("- ⚠️ 有 %d 处内容因预算被压缩（见文末「降级记录」）"
                     % len(degraded))
    lines.append("")
    lines.append("> 读法：先看「规则」，再在「技能索引」里定位需要的技能并读取其正文，"
                 "工具清单用于确认可用动作。索引条目不是已装载内容。")
    return "\n".join(lines) + "\n"


def _chain_rows(docs) -> List[Dict[str, Any]]:
    return [{"path": getattr(d, "rel_path", ""), "depth": getattr(d, "depth", 0),
             "always": bool(getattr(d, "always_apply", False))} for d in docs]


def agents_docs_merged(docs) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for d in docs:
        out.update(getattr(d, "rules", {}) or {})
    return out


def _plan_dict(comp: Compilation, cfg: Dict[str, Any], query: str,
               profile: str, root: str, usable: Dict[str, int]) -> Dict[str, Any]:
    ws = comp.workspace
    sel = comp.selection
    alloc = comp.allocation
    gate = comp.gate

    plan: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generator": {"name": "ctxport", "version": __version__,
                      "build": BUILD_ID},
        "workspace": {
            "root": root,
            "cwd": ws.cwd if ws else ".",
            "fingerprint": ws.fingerprint if ws else "",
        },
        "profile": profile,
        "query": query,
        "context_fingerprint": hashing.short(comp.context, 32) if comp.context else "",
        "layers": {},
        "budget": alloc.to_dict() if alloc else {},
        "gate": gate.to_dict() if gate else {},
        "selection": sel.to_dict() if sel else {},
        "items": [i.to_dict() for i in comp.items],
        "costs": usable,
        "warnings": comp.warnings,
        "stats": {
            "agents": len(ws.agents) if ws else 0,
            "skills_found": len(ws.skills) if ws else 0,
            "skills_selected": len(sel.items) if sel else 0,
            "tools_found": len(ws.tools) if ws else 0,
            "errors": len(ws.errors) if ws else 0,
        },
    }

    if ws:
        plan["layers"] = {
            "agents": [a.to_dict() for a in ws.agents],
            "skills": [s.to_dict() for s in ws.skills],
            "tools": [{"name": t.name, "server": t.server,
                       "required": t.required, "source": t.source}
                      for t in ws.tools],
        }
        plan["capabilities"] = {
            "provided": {k: v for k, v in sorted(
                ws.provided_capabilities().items())},
            "demanded": planner.demands(ws.skills),
        }
        plan["conflicts"] = {
            "agents": _agent_rule_conflicts(ws),
            "tools": mcpspec.conflicts(ws.tools),
        }
    return plan


def _agent_rule_conflicts(ws: ws_mod.Workspace) -> List[Dict[str, Any]]:
    from ctxport.parser import agentsmd
    return agentsmd.detect_conflicts(ws.agents)


# ---------------------------------------------------------------------------
# 便捷入口
# ---------------------------------------------------------------------------

def compile_workspace(root: str, cfg: Dict[str, Any], **kw: Any) -> Compilation:
    """一步到位：扫描 + 编译。"""
    ws_cfg = cfg.get("workspace") or {}
    ws = ws_mod.build(
        root,
        cwd=str(ws_cfg.get("cwd") or "."),
        ignore_dirs=ws_cfg.get("ignore_dirs") or [],
        ignore_globs=ws_cfg.get("ignore_globs") or [],
        respect_gitignore=bool(ws_cfg.get("respect_gitignore", True)),
        explicit_files=kw.pop("explicit_files", None),
    )
    return compile_ws(ws, cfg, **kw)


def semantic_diff(a: Dict[str, Any], b: Dict[str, Any]) -> List[str]:
    """比较两份 plan，输出人读差异。CI 里判断「这次改动影响了什么」。"""
    out: List[str] = []
    fa, fb = a.get("context_fingerprint"), b.get("context_fingerprint")
    if fa != fb:
        out.append("context 指纹: %s -> %s" % (fa or "-", fb or "-"))

    ua = (a.get("budget") or {}).get("used")
    ub = (b.get("budget") or {}).get("used")
    if ua != ub:
        out.append("预算占用: %s -> %s" % (ua, ub))

    sa = set((a.get("selection") or {}).get("order") or [])
    sb = set((b.get("selection") or {}).get("order") or [])
    if sa - sb:
        out.append("移除的技能: %s" % ", ".join(sorted(sa - sb)))
    if sb - sa:
        out.append("新增的技能: %s" % ", ".join(sorted(sb - sa)))

    ta = {t["name"] for t in (a.get("layers") or {}).get("tools") or []}
    tb = {t["name"] for t in (b.get("layers") or {}).get("tools") or []}
    if ta - tb:
        out.append("移除的工具: %s" % ", ".join(sorted(ta - tb)))
    if tb - ta:
        out.append("新增的工具: %s" % ", ".join(sorted(tb - ta)))

    return out or ["无实质变化"]
