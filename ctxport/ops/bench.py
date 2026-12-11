"""基准与 synth：生成合成工作区、压测编译链路。

为什么需要「合成工作区」：
  真实仓库里 SKILL 通常只有 5~20 个，覆盖不到「200 个 SKILL、预算严重不足」
  这种场景。而生产上恰恰是这种场景会翻车（降级逻辑走错分支）。
  synth 用确定性随机生成可控规模的仓库，bench 才有的放矢。

所有随机走 LCG，同 seed 同机器/不同机器都生成同一份内容。
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, Dict, List, Optional

from ctxport.util import lcg, paths

_WORDS = ("部署 测试 回滚 迁移 索引 缓存 预算 触发 分桶 校验 回放 灰度 "
          "灰度发布 熔断 限流 采样 压缩 归档 审计 权限 密钥 证书 队列 "
          "调度 重试 幂等 事务 快照 增量 全量 血缘 指标 告警").split()

_EN = ("deploy test rollback migrate index cache budget trigger bucket "
       "verify replay canary circuit limit sample compress archive audit "
       "auth secret cert queue schedule retry idempotent txn snapshot "
       "incremental full lineage metric alert").split()


def _sentence(r: "lcg.Lcg", n: int) -> str:
    parts = []
    for _ in range(n):
        if r.next_u32() & 1:
            parts.append(r.choice(_WORDS))
        else:
            parts.append(r.choice(_EN))
    return " ".join(parts)


def build_workspace(target: str, skills: int = 40, agents: int = 8,
                    tools_per_server: int = 12, servers: int = 2,
                    seed: int = 20261211) -> Dict[str, Any]:
    """生成一个可控规模的工作区。返回统计信息。"""
    r = lcg.Lcg(seed)
    os.makedirs(os.path.join(target, "skills"), exist_ok=True)
    os.makedirs(os.path.join(target, "specs"), exist_ok=True)
    os.makedirs(os.path.join(target, "templates"), exist_ok=True)

    ids: List[str] = []
    for i in range(skills):
        sid = "skill-%03d" % i
        ids.append(sid)
        d = os.path.join(target, "skills", sid)
        os.makedirs(d, exist_ok=True)

        # 30% 有依赖，指向前面的技能（保证无环）
        deps: List[str] = []
        if i > 0 and (r.next_u32() % 10) < 3:
            deps.append(ids[r.below(i)])

        triggers = [_sentence(r, 1), _sentence(r, 1)]
        body_lines = ["# %s" % sid, ""]
        body_lines.append(_sentence(r, 18) + "。")
        for sec in range(2 + r.below(3)):
            body_lines.append("")
            body_lines.append("## 段落%d %s" % (sec, _sentence(r, 2)))
            body_lines.append("")
            for _ in range(3 + r.below(6)):
                body_lines.append("%d. %s。" % (1, _sentence(r, 10)))
            if (r.next_u32() % 3) == 0:
                body_lines.append("")
                body_lines.append("## 示例")
                body_lines.append("")
                body_lines.append("```bash")
                body_lines.append("$ %s" % _sentence(r, 3))
                body_lines.append("```")

        fm = [
            "---",
            "name: %s" % sid,
            "description: %s" % _sentence(r, 14),
            "triggers: [%s]" % ", ".join(triggers),
            "priority: %d" % (r.below(100) + 1),
        ]
        if deps:
            fm.append("dependencies: [%s]" % ", ".join(deps))
        if (r.next_u32() % 8) == 0:
            fm.append("always_apply: true")
        fm.append("---")
        with open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8") as f:
            f.write("\n".join(fm + body_lines) + "\n")

    for i in range(agents):
        d = os.path.join(target, "mod%d" % i)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "AGENTS.md"), "w", encoding="utf-8") as f:
            f.write("---\nname: mod%d\nscope: [mod%d]\nrule_%d: %s\n---\n\n"
                    "# 模块 %d 约定\n\n- %s\n- %s\n"
                    % (i, i, i, _sentence(r, 3), i, _sentence(r, 12),
                       _sentence(r, 12)))

    with open(os.path.join(target, "AGENTS.md"), "w", encoding="utf-8") as f:
        f.write("---\nname: root\nalways_apply: true\nstyle: spaces\n---\n\n"
                "# 根约定\n\n- %s\n- %s\n" % (_sentence(r, 10), _sentence(r, 10)))

    for s in range(servers):
        tools = []
        for t in range(tools_per_server):
            name = "s%d_tool_%02d" % (s, t)
            props = {"arg_%d" % k: {"type": "string",
                                    "description": _sentence(r, 6)}
                     for k in range(1 + r.below(3))}
            tools.append({
                "name": name,
                "description": "%s。%s。" % (_sentence(r, 6), _sentence(r, 20)),
                "inputSchema": {"type": "object", "properties": props,
                                "required": list(props)[:1]},
            })
        with open(os.path.join(target, "specs", "server%d.json" % s),
                  "w", encoding="utf-8") as f:
            json.dump({"server": "server%d" % s, "tools": tools}, f,
                      ensure_ascii=False, indent=1)

    return {"skills": skills, "agents": agents + 1,
            "tools": servers * tools_per_server, "seed": seed}


def bench(root: str, cfg: Dict[str, Any], rounds: int = 3,
          queries: Optional[List[str]] = None) -> Dict[str, Any]:
    """跑编译并统计耗时与预算。"""
    from ctxport.compile import compiler
    from ctxport.discovery import workspace as ws_mod

    qs = queries or ["", "deploy the service", "跑测试并回滚"]
    ws_cfg = cfg["workspace"]

    t0 = time.perf_counter()
    ws = ws_mod.build(root, cwd=ws_cfg["cwd"],
                      ignore_dirs=ws_cfg["ignore_dirs"],
                      ignore_globs=ws_cfg["ignore_globs"],
                      respect_gitignore=ws_cfg["respect_gitignore"])
    scan_ms = (time.perf_counter() - t0) * 1000

    results = []
    for q in qs:
        times = []
        comp = None
        for _ in range(max(1, rounds)):
            t = time.perf_counter()
            comp = compiler.compile_ws(ws, cfg, query=q)
            times.append((time.perf_counter() - t) * 1000)
        results.append({
            "query": q or "(空)",
            "ms_min": round(min(times), 1),
            "ms_avg": round(sum(times) / len(times), 1),
            "ms_max": round(max(times), 1),
            "tokens": comp.costs.get("final", 0) if comp else 0,
            "skills": len(comp.selection.items) if comp and comp.selection else 0,
            "degraded": len(comp.allocation.actions) if comp and comp.allocation else 0,
            "ok": bool(comp and comp.ok),
        })

    return {
        "workspace": {"root": root, "scan_ms": round(scan_ms, 1),
                      "skills": len(ws.skills), "agents": len(ws.agents),
                      "tools": len(ws.tools)},
        "rounds": rounds,
        "results": results,
    }


def render_bench(data: Dict[str, Any]) -> List[str]:
    from ctxport.cli import ui
    out = []
    w = data["workspace"]
    out.append("扫描 %.1fms：%d 技能 / %d AGENTS / %d 工具"
               % (w["scan_ms"], w["skills"], w["agents"], w["tools"]))
    out.append("")
    rows = [[r["query"][:24], str(r["ms_min"]), str(r["ms_avg"]),
             str(r["ms_max"]), str(r["tokens"]), str(r["skills"]),
             str(r["degraded"])] for r in data["results"]]
    out.extend(ui.table(rows, ["查询", "min(ms)", "avg(ms)", "max(ms)",
                               "tokens", "技能", "降级"]))
    return out


def write_workspace(target: str, **kw: Any) -> Dict[str, Any]:
    stats = build_workspace(target, **kw)
    cfg_path = os.path.join(target, "ctxport.yaml")
    if not os.path.exists(cfg_path):
        with open(cfg_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(
                "version: 1\n"
                "workspace:\n  cwd: '.'\n"
                "budget:\n  total: 16000\n  strategy: shrink-flex\n"
                "skills:\n  mode: index\n  max_index_entries: 60\n"
                "tools:\n  detail: brief\n  max_tools: 30\n  sources:\n"
                + "".join("    - path: specs/server%d.json\n      server: server%d\n"
                          % (i, i) for i in range(kw.get("servers", 2))))
    return stats
