"""doctor：一条命令把环境、配置、工作区、产物全部自检一遍。

输出格式固定为 `[OK]/[WARN]/[FAIL] 检查项 说明`，
原因很实在：CI 里大家都会 `ctxport doctor | grep '\[FAIL\]'`，
格式一变上游脚本就断。
"""

from __future__ import annotations

import os
import sys
from typing import Any, Dict, List, Tuple

from ctxport.cli import ui
from ctxport.config import loader as cfg_loader
from ctxport.config import schema as cfg_schema
from ctxport.discovery import scanner, workspace as ws_mod
from ctxport.errors import CtxportError
from ctxport.index import dependency, planner
from ctxport.ops import consistency
from ctxport.parser import mcpspec
from ctxport.render import template_render
from ctxport.version import __version__

Check = Tuple[str, str, str]      # level, name, detail


def _add(items: List[Check], level: str, name: str, detail: str) -> None:
    items.append((level, name, detail))


def run(root: str, config: str = "", profile: str = None) -> List[Check]:
    items: List[Check] = []

    # 1. 运行时
    _add(items, "OK", "python", "%s" % sys.version.split()[0])
    if sys.version_info < (3, 8):
        _add(items, "FAIL", "python.version", "需要 Python 3.8+")
    _add(items, "OK", "ctxport", __version__)

    # 2. 目录
    if not os.path.isdir(root):
        _add(items, "FAIL", "workspace.root", "目录不存在: %s" % root)
        return items
    _add(items, "OK", "workspace.root", os.path.abspath(root))

    # 3. 配置
    try:
        lc = cfg_loader.load(root, config or None, profile)
        _add(items, "OK", "config", "来源: %s" % " + ".join(lc.sources))
        for line in cfg_schema.describe(lc.data):
            _add(items, "OK", "config.value", line)
    except CtxportError as exc:
        _add(items, "FAIL", "config", str(exc))
        return items

    cfg = lc.data

    # 4. 扫描
    ws_cfg = cfg["workspace"]
    try:
        res = scanner.scan(root, ws_cfg["ignore_dirs"], ws_cfg["ignore_globs"],
                           ws_cfg["respect_gitignore"])
        _add(items, "OK", "scan",
             "目录 %d 个，AGENTS %d / SKILL %d / 工具 %d"
             % (res.scanned_dirs, len(res.agents), len(res.skills),
                len(res.tools)))
        for w in res.warnings[:5]:
            _add(items, "WARN", "scan.warning", w)
    except OSError as exc:
        _add(items, "FAIL", "scan", str(exc))
        return items

    # 5. 解析
    ws = ws_mod.build(root, cwd=ws_cfg["cwd"],
                      ignore_dirs=ws_cfg["ignore_dirs"],
                      ignore_globs=ws_cfg["ignore_globs"],
                      respect_gitignore=ws_cfg["respect_gitignore"])
    if ws.errors:
        for e in ws.errors[:10]:
            _add(items, "FAIL", "parse", e)
    else:
        _add(items, "OK", "parse", "AGENTS %d / SKILL %d / 工具 %d 全部解析通过"
             % (len(ws.agents), len(ws.skills), len(ws.tools)))

    # 6. 技能自检
    from ctxport.parser import skillmd
    skill_problems = []
    for s in ws.skills:
        skill_problems.extend(skillmd.validate(s))
    if skill_problems:
        for p in skill_problems[:10]:
            _add(items, "WARN", "skill", p)
    else:
        _add(items, "OK", "skill", "%d 个技能自检通过" % len(ws.skills))

    # 7. 依赖图
    graph = planner.build_graph(ws.skills)
    missing = dependency.missing_dependencies(graph, [s.id for s in ws.skills])
    cyc = dependency.detect_cycle(graph)
    if cyc:
        _add(items, "FAIL", "dependency.cycle", " -> ".join(cyc))
    elif missing:
        for src, dst in missing[:10]:
            _add(items, "FAIL", "dependency", "%s 依赖不存在的 %s" % (src, dst))
    else:
        _add(items, "OK", "dependency",
             "%d 个节点 %d 条边，无环"
             % (len(graph), sum(len(graph.edges(n)) for n in graph.nodes)))

    # 8. 模板
    tpl_problems = template_render.check(root, cfg)
    if not os.path.isfile(os.path.join(
            root, cfg["templates"]["root"], cfg["templates"]["entry"])):
        _add(items, "WARN", "template",
             "没有模板文件，将使用内建骨架（可以跑但不可定制）")
    for p in tpl_problems[:10]:
        _add(items, "FAIL", "template", p)
    if not tpl_problems and not any(name == "template" for _l, name, _d in items):
        _add(items, "OK", "template", "语法与变量检查通过")

    # 9. 工具
    for c in mcpspec.conflicts(ws.tools):
        _add(items, "WARN", "tools.conflict",
             "%s 在多处定义且 schema 不同: %s" % (c["name"], c["servers"]))
    from ctxport.util import jsonschema_lite as jsl
    lint_count = 0
    for t in ws.tools:
        for p in jsl.lint(t.parameters, t.name):
            lint_count += 1
            if lint_count <= 5:
                _add(items, "WARN", "tools.schema", p)
    if not mcpspec.conflicts(ws.tools) and not lint_count:
        _add(items, "OK", "tools", "%d 个工具定义合法" % len(ws.tools))

    # 10. 一致性
    for p in consistency.skill_paths_exist(root, ws.skills)[:5]:
        _add(items, "FAIL", "consistency", p)

    return items


def render(items: List[Check], as_json: bool = False) -> int:
    fails = [i for i in items if i[0] == "FAIL"]
    warns = [i for i in items if i[0] == "WARN"]

    if as_json:
        from ctxport.util import jsonx
        print(jsonx.dumps_stable({
            "ok": not fails,
            "checks": [{"level": l, "name": n, "detail": d}
                       for l, n, d in items],
            "summary": {"total": len(items), "ok": len(items) - len(fails) - len(warns),
                        "warn": len(warns), "fail": len(fails)},
        }))
        return 0 if not fails else 4

    print(ui.section("ctxport doctor"))
    for level, name, detail in items:
        if level == "FAIL":
            tag = ui.err("[FAIL]")
        elif level == "WARN":
            tag = ui.warn("[WARN]")
        else:
            tag = ui.ok("[ OK ]")
        print("  %s %-24s %s" % (tag, name, detail))

    print()
    total = len(items)
    print("  检查 %d 项：通过 %d，提醒 %d，失败 %d"
          % (total, total - len(fails) - len(warns), len(warns), len(fails)))
    if fails:
        print("  " + ui.err("%s 有 %d 项失败，修复后再编译"
                            % (ui.sym("fail"), len(fails))))
        return 4
    print("  " + ui.ok("%s 环境健康" % ui.sym("ok")))
    return 0
