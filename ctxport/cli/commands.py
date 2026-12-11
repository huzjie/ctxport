"""命令实现：compile / check / explain / budget / tools / capabilities。

每个函数签名统一为 `fn(args, ctx) -> int`，返回退出码。
统一签名让 main.py 的分发表可以只有一行。
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

from ctxport.cli import ui
from ctxport.compile import compiler
from ctxport.config import loader as cfg_loader
from ctxport.config import schema as cfg_schema
from ctxport.discovery import workspace as ws_mod
from ctxport.errors import CtxportError
from ctxport.index import capability, dependency, planner
from ctxport.parser import mcpspec
from ctxport.util import jsonx, paths, tokencount
from ctxport.cli.const import VERSION_LINE as BUILD_VERSION_LINE


def _load(args: Any) -> Any:
    overrides: Dict[str, Any] = {}
    if getattr(args, "budget", None):
        overrides.setdefault("budget", {})["total"] = int(args.budget)
    if getattr(args, "strategy", None):
        overrides.setdefault("budget", {})["strategy"] = args.strategy
    if getattr(args, "cwd_dir", None):
        overrides.setdefault("workspace", {})["cwd"] = args.cwd_dir
    return cfg_loader.load(args.root, args.config, args.profile,
                           overrides or None)


def _emit(payload: Any, as_json: bool) -> None:
    if as_json:
        print(jsonx.dumps_stable(payload))


# ---------------------------------------------------------------------------
# compile
# ---------------------------------------------------------------------------

def compile_cmd(args: Any) -> int:
    lc = _load(args)
    files = None
    if getattr(args, "files", None):
        from ctxport.discovery import scanner
        files = scanner.expand_explicit(args.root, args.files)

    forced = _split(args.include)
    excluded = _split(args.exclude)

    comp = compiler.compile_workspace(
        args.root, lc.data, query=args.query or "",
        profile=args.profile or "", forced=forced, excluded=excluded,
        files=files, explicit_files=files)

    if not comp.ok:
        for w in comp.warnings:
            print(ui.err("%s %s" % (ui.sym("fail"), w)))
        _emit(comp.plan, args.json)
        return 4

    out_dir = os.path.join(args.root, lc.data["output"]["dir"])
    ctx_name = lc.data["output"]["files"]["context"]
    plan_name = lc.data["output"]["files"]["plan"]

    if args.stdout:
        print(comp.context)
    else:
        os.makedirs(out_dir, exist_ok=True)
        ctx_path = os.path.join(out_dir, ctx_name)
        with open(ctx_path, "w", encoding="utf-8", newline="") as f:
            f.write(comp.context)
        plan_path = os.path.join(out_dir, plan_name)
        with open(plan_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(jsonx.dumps_stable(comp.plan))

        if not args.json:
            print(ui.ok("%s 已生成上下文 %s（%s chars / ~%s tokens）"
                        % (ui.sym("ok"), paths.relpath(args.root, ctx_path),
                           len(comp.context),
                           comp.costs.get("final", 0))))
            print(ui.dim("   计划文件 %s" % paths.relpath(args.root, plan_path)))
            _print_budget_summary(comp)

    for w in comp.warnings:
        print(ui.warn("%s %s" % (ui.sym("warn"), w)))

    _emit(comp.plan, args.json)
    return 0


def _print_budget_summary(comp: compiler.Compilation) -> None:
    alloc = comp.allocation
    if not alloc:
        return
    used, avail = alloc.used, alloc.available
    print("   预算 [%s] %s / %s tokens (%s)"
          % (ui.bar(used, max(avail, 1)), used, avail, ui.pct(used, max(avail, 1))))
    if alloc.actions:
        print(ui.dim("   降级 %d 处：%s" % (
            len(alloc.actions),
            ", ".join("%s→%s" % (a["key"], a["to"]) for a in alloc.actions))))


# ---------------------------------------------------------------------------
# check
# ---------------------------------------------------------------------------

def check_cmd(args: Any) -> int:
    lc = _load(args)
    root = args.root
    problems: List[Dict[str, str]] = []
    lines: List[str] = []

    # 1. 模板
    from ctxport.render import template_render
    for p in template_render.check(root, lc.data):
        problems.append({"level": "error", "area": "template", "message": p})

    # 2. workspace 扫描
    ws_cfg = lc.data["workspace"]
    ws = ws_mod.build(root, cwd=ws_cfg["cwd"],
                      ignore_dirs=ws_cfg["ignore_dirs"],
                      ignore_globs=ws_cfg["ignore_globs"],
                      respect_gitignore=ws_cfg["respect_gitignore"])
    for e in ws.errors:
        problems.append({"level": "error", "area": "parse", "message": e})

    # 3. skill 自检
    from ctxport.parser import skillmd
    for s in ws.skills:
        for p in skillmd.validate(s):
            problems.append({"level": "warn", "area": "skill", "message": p})

    # 4. 依赖图
    graph = planner.build_graph(ws.skills)
    missing = dependency.missing_dependencies(graph,
                                              [s.id for s in ws.skills])
    for src, dst in missing:
        problems.append({"level": "error", "area": "dependency",
                         "message": "%s 依赖不存在的 %s" % (src, dst)})
    cyc = dependency.detect_cycle(graph)
    if cyc:
        problems.append({"level": "error", "area": "dependency",
                         "message": "依赖环: " + " -> ".join(cyc)})
    for comp_group in dependency.strongly_connected(graph):
        if not cyc or comp_group != cyc[:-1]:
            problems.append({"level": "warn", "area": "dependency",
                             "message": "强连通分量（环）: %s"
                                        % " ".join(comp_group)})

    # 5. 能力
    provided = set(ws.provided_capabilities())
    rows = capability.matrix(ws.provided_capabilities(),
                             planner.demands(ws.skills))
    for row in capability.missing(rows):
        problems.append({"level": "error", "area": "capability",
                         "message": "能力 %r 被 %s 需要，但没有提供方"
                                    % (row["capability"],
                                       ", ".join(row["consumers"]))})

    # 6. 工具
    for c in mcpspec.conflicts(ws.tools):
        problems.append({"level": "warn", "area": "tools",
                         "message": "工具 %s 在多个 server 里 schema 不一致: %s"
                                    % (c["name"], c["servers"])})
    from ctxport.util import jsonschema_lite as jsl
    for t in ws.tools:
        for p in jsl.lint(t.parameters, "tool: " + t.name):
            problems.append({"level": "warn", "area": "tools", "message": p})

    # 7. 配置引用的文件
    exist = [f.rel for f in ws.scan.agents + ws.scan.skills + ws.scan.tools] \
        if ws.scan else []
    for p in cfg_loader.check_refs(lc.data, exist):
        problems.append({"level": "error", "area": "config", "message": p})

    # 8. 预算可行性
    comp = compiler.compile_ws(ws, lc.data, query=args.query or "")
    for w in comp.warnings:
        problems.append({"level": "warn", "area": "budget", "message": w})

    errors = [p for p in problems if p["level"] == "error"]
    warns = [p for p in problems if p["level"] == "warn"]

    if args.json:
        _emit({"ok": not errors, "errors": errors, "warnings": warns,
               "workspace": ws.to_dict()}, True)
        return 0 if not errors else 4

    print(ui.section("检查结果"))
    print("  文件      AGENTS %d / SKILL %d / 工具定义 %d"
          % (len(ws.agents), len(ws.skills), len(ws.tools)))
    print("  技能选中  %d" % (len(comp.selection.items) if comp.selection else 0))
    print("  能力      %d 个已提供，%d 个有缺口"
          % (len(provided), len(capability.missing(rows))))

    if problems:
        print()
        for p in problems:
            tag = ui.err("ERROR") if p["level"] == "error" else ui.warn(" WARN")
            print("  %s [%s] %s" % (tag, p["area"], p["message"]))
    else:
        print()
        print("  " + ui.ok(ui.sym("ok") + " 没有问题"))

    print()
    if errors:
        print(ui.err("✗ %d 个错误，%d 条提醒" % (len(errors), len(warns))))
        return 4
    print(ui.ok(ui.sym("ok") + " 检查通过（%d 条提醒）" % len(warns)))
    return 0


# ---------------------------------------------------------------------------
# explain
# ---------------------------------------------------------------------------

def explain_cmd(args: Any) -> int:
    lc = _load(args)
    ws_cfg = lc.data["workspace"]
    ws = ws_mod.build(args.root, cwd=ws_cfg["cwd"],
                      ignore_dirs=ws_cfg["ignore_dirs"],
                      ignore_globs=ws_cfg["ignore_globs"],
                      respect_gitignore=ws_cfg["respect_gitignore"])
    sel = planner.plan(ws.skills, lc.data, query=args.query or "",
                       forced=_split(args.include))

    if args.json:
        _emit({"selection": sel.to_dict(),
               "workspace": ws.to_dict()}, True)
        return 0

    print(ui.section("装载决策"))
    print("  查询: %s" % (args.query or "(未提供，仅按常驻/优先级)"))
    print()
    for line in planner.explain(sel):
        print("  " + line)

    if args.tree:
        print()
        print(ui.section("依赖图"))
        for i, s in enumerate(ws.skills):
            last = i == len(ws.skills) - 1
            print("  %s %s" % ("`-" if last else "|-", s.id))
            deps = s.dependencies or []
            for j, d in enumerate(deps):
                print("  %s  %s %s" % (" " if last else "|",
                                       "`-" if j == len(deps) - 1 else "|-", d))
    return 0


# ---------------------------------------------------------------------------
# budget
# ---------------------------------------------------------------------------

def budget_cmd(args: Any) -> int:
    lc = _load(args)
    ws = ws_mod.build(args.root, cwd=lc.data["workspace"]["cwd"],
                      ignore_dirs=lc.data["workspace"]["ignore_dirs"],
                      ignore_globs=lc.data["workspace"]["ignore_globs"],
                      respect_gitignore=lc.data["workspace"]["respect_gitignore"])
    comp = compiler.compile_ws(ws, lc.data, query=args.query or "")
    alloc = comp.allocation

    if args.json:
        _emit({"budget": alloc.to_dict() if alloc else {},
               "costs": comp.costs,
               "items": [i.to_dict() for i in comp.items]}, True)
        return 0

    print(ui.section("预算明细"))
    if alloc:
        for line in _budget_lines(alloc):
            print("  " + line)

    print()
    rows = []
    for kind, slot in sorted(
            __import__("ctxport.budget.allocator", fromlist=["x"])
            .by_kind(comp.items).items()):
        rows.append([kind, str(slot["count"]), str(slot["cost"]),
                     str(slot["original"]),
                     ui.pct(slot["original"] - slot["cost"], slot["original"])])
    for line in ui.table(rows, ["层", "单元", "占用", "原始", "省下"]):
        print("  " + line)
    return 0


def _budget_lines(alloc: Any) -> List[str]:
    return [
        "总量 %d  预留 %d  可用 %d  已用 %d  余量 %d"
        % (alloc.budget, alloc.reserved, alloc.available, alloc.used,
           alloc.headroom),
        "占用率 [%s] %s" % (ui.bar(alloc.used, max(alloc.available, 1)),
                            ui.pct(alloc.used, max(alloc.available, 1))),
        "策略 %s" % alloc.strategy,
    ]


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------

def tools_cmd(args: Any) -> int:
    lc = _load(args)
    ws = ws_mod.build(args.root, cwd=lc.data["workspace"]["cwd"],
                      ignore_dirs=lc.data["workspace"]["ignore_dirs"],
                      ignore_globs=lc.data["workspace"]["ignore_globs"],
                      respect_gitignore=lc.data["workspace"]["respect_gitignore"])

    detail = args.detail or lc.data["tools"]["detail"]
    saved = mcpspec.estimate_savings(ws.tools, detail)

    if args.json:
        _emit({"count": len(ws.tools), "detail": detail,
               "savings": saved,
               "tools": [mcpspec.shrink(t, detail) for t in ws.tools]}, True)
        return 0

    print(ui.section("工具清单"))
    print("  共 %d 个，档位 %s" % (len(ws.tools), detail))
    print("  原始 %d 字符 → 裁剪后 %d 字符（省 %s）"
          % (saved["before_chars"], saved["after_chars"],
             str(saved["saved_percent"]) + "%"))
    print()
    current = None
    for t in sorted(ws.tools, key=lambda x: (x.server, x.name)):
        if t.server != current:
            print("  " + ui.bold("[%s]" % t.server))
            current = t.server
        req = " ".join("*" + r for r in t.required) if t.required else "-"
        print("    %-28s 必填: %s" % (t.name, req))
    conflicts = mcpspec.conflicts(ws.tools)
    if conflicts:
        print()
        for c in conflicts:
            print("  " + ui.warn("%s 在多处定义且 schema 不同: %s"
                                 % (c["name"], c["servers"])))
    return 0


# ---------------------------------------------------------------------------
# capabilities
# ---------------------------------------------------------------------------

def capabilities_cmd(args: Any) -> int:
    lc = _load(args)
    ws = ws_mod.build(args.root, cwd=lc.data["workspace"]["cwd"],
                      ignore_dirs=lc.data["workspace"]["ignore_dirs"],
                      ignore_globs=lc.data["workspace"]["ignore_globs"],
                      respect_gitignore=lc.data["workspace"]["respect_gitignore"])
    rows = capability.matrix(ws.provided_capabilities(),
                             planner.demands(ws.skills))

    if args.json:
        _emit({"matrix": rows,
               "missing": capability.missing(rows)}, True)
        return 0 if not capability.missing(rows) else 4

    print(ui.section("能力矩阵"))
    table_rows = [[r["capability"], ",".join(r["providers"]) or "-",
                   ",".join(r["consumers"]) or "-",
                   {"ok": ui.ok("正常"), "missing": ui.err("缺口"),
                    "unused": ui.dim("未用")}[r["status"]]]
                  for r in rows]
    for line in ui.table(table_rows,
                         ["能力", "提供方", "需求方", "状态"]):
        print("  " + line)
    miss = capability.missing(rows)
    if miss:
        print()
        print(ui.err("✗ %d 个能力没有提供方，相关步骤会被跳过" % len(miss)))
        return 4
    return 0


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------

def _split(value: Optional[str]) -> List[str]:
    if not value:
        return []
    out = []
    for part in value.replace(";", ",").split(","):
        p = part.strip()
        if p:
            out.append(p)
    return out


def config_cmd(args: Any) -> int:
    lc = _load(args)
    if args.json:
        _emit(lc.data, True)
        return 0
    print(ui.section("生效配置"))
    print("  来源: %s" % " + ".join(lc.sources))
    print()
    for line in cfg_schema.describe(lc.data):
        print("  " + line)
    if args.explain:
        base = cfg_schema.validate({})
        diff = cfg_loader.diff_report(base, lc.data)
        if diff:
            print()
            print(ui.section("与默认值差异"))
            for line in diff:
                print("  " + line)
    return 0


def version_cmd(args: Any) -> int:
    if getattr(args, "json", False):
        _emit({"version": __import__("ctxport.version",
                                     fromlist=["x"]).BUILD_ID}, True)
    else:
        print(BUILD_VERSION_LINE)
    return 0
