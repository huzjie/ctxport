"""Workspace：把扫描结果 + 清单收敛成编译器的输入。

这一层是「一次扫描、多次编译」的边界：
扫描是 IO 密集的，编译是 CPU 密集的。把扫描结果缓存成 Workspace，
`ctxport check` 跑 lint 时就不用重复读盘。
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from ctxport.discovery import manifest as manifest_mod
from ctxport.discovery import scanner
from ctxport.errors import SourceError
from ctxport.parser import agentsmd, mcpspec, skillmd
from ctxport.util import hashing, jsonx, paths

MAX_PARSE_ERRORS = 50


class Workspace:
    __slots__ = ("root", "cwd", "agents", "skills", "tools", "manifest",
                 "warnings", "errors", "scan", "fingerprint")

    def __init__(self, root: str, cwd: str = ".") -> None:
        self.root = os.path.abspath(root)
        self.cwd = paths.normalize(cwd)
        self.agents: List[agentsmd.AgentsDoc] = []
        self.skills: List[skillmd.Skill] = []
        self.tools: List[mcpspec.ToolSpec] = []
        self.manifest = manifest_mod.ManifestData()
        self.warnings: List[str] = []
        self.errors: List[str] = []
        self.scan: Optional[scanner.ScanResult] = None
        self.fingerprint = ""

    # -- 派生视图 ---------------------------------------------------------

    @property
    def skill_map(self) -> Dict[str, skillmd.Skill]:
        return {s.id: s for s in self.skills}

    @property
    def tool_map(self) -> Dict[str, mcpspec.ToolSpec]:
        return {t.name: t for t in self.tools}

    @property
    def agent_map(self) -> Dict[str, agentsmd.AgentsDoc]:
        return {a.rel_path: a for a in self.agents}

    def provided_capabilities(self) -> Dict[str, List[str]]:
        caps: Dict[str, List[str]] = {}
        for s in self.skills:
            # `provides` 是「我提供什么」，`requires_capabilities` 是「我需要什么」。
            # 两者方向相反，混用会让 GATE 阶段把依赖方当成提供方。
            for cap in (s.meta.get("provides") or []):
                caps.setdefault(str(cap), []).append(s.id)
        return manifest_mod.provided_capabilities(self.manifest, caps)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "root": self.root,
            "cwd": self.cwd,
            "fingerprint": self.fingerprint,
            "agents": [a.to_dict() for a in self.agents],
            "skills": [s.to_dict() for s in self.skills],
            "tools": [{"name": t.name, "server": t.server,
                       "source": t.source} for t in self.tools],
            "manifest": self.manifest.to_dict(),
            "warnings": list(self.warnings),
            "errors": list(self.errors),
        }

    def _record_error(self, msg: str) -> None:
        """记录解析失败。不抛异常：单个坏文件不该阻断整次编译，
        但必须显式出现在 errors 里——否则「少了一段内容」没人知道。"""
        if len(self.errors) < MAX_PARSE_ERRORS:
            self.errors.append(msg)
        elif len(self.errors) == MAX_PARSE_ERRORS:
            self.errors.append("（错误过多，后续省略）")


def build(root: str, cwd: str = ".", ignore_dirs=(),
          ignore_globs=(), respect_gitignore: bool = True,
          explicit_files: Optional[List[str]] = None) -> Workspace:
    """扫描 + 解析，返回 Workspace。"""
    ws = Workspace(root, cwd)
    if not os.path.isdir(ws.root):
        raise SourceError("workspace 根目录不存在: %s" % ws.root)

    scan = scanner.scan(ws.root, ignore_dirs, ignore_globs, respect_gitignore)
    ws.scan = scan
    ws.warnings.extend(scan.warnings)

    if explicit_files is not None:
        allowed = set(explicit_files)
        scan.agents = [f for f in scan.agents if f.rel in allowed]
        scan.skills = [f for f in scan.skills if f.rel in allowed]
        scan.tools = [f for f in scan.tools if f.rel in allowed]

    _load_agents(ws, scan.agents)
    _load_skills(ws, scan.skills)
    _load_tools(ws, scan.tools)
    ws.manifest = manifest_mod.load(ws.root)

    ws.fingerprint = hashing.fold_short(
        *[a.fingerprint for a in ws.agents],
        *[s.fingerprint for s in ws.skills],
        *[t.name + ":" + str(len(t.properties)) for t in ws.tools],
        ws.manifest.to_dict(),
    )
    return ws


def _load_agents(ws: Workspace, files: List[scanner.FoundFile]) -> None:
    for f in files:
        try:
            doc = agentsmd.from_file(f.abs, ws.root)
        except Exception as exc:                # noqa: BLE001
            ws._record_error("AGENTS.md 解析失败 %s: %s" % (f.rel, exc))
            continue
        ws.agents.append(doc)
    ws.agents.sort(key=lambda d: (d.depth, d.rel_path))


def _load_skills(ws: Workspace, files: List[scanner.FoundFile]) -> None:
    seen: Dict[str, str] = {}
    for f in files:
        try:
            sk = skillmd.from_file(f.abs, ws.root)
        except Exception as exc:                # noqa: BLE001
            ws._record_error("SKILL.md 解析失败 %s: %s" % (f.rel, exc))
            continue
        if sk.id in seen:
            # 同名 skill 两份定义 = 加载哪一份取决于目录顺序，必须报出来
            ws._record_error(
                "SKILL id 重复: %r (%s 与 %s)" % (sk.id, seen[sk.id], sk.rel_path))
            continue
        seen[sk.id] = sk.rel_path
        ws.skills.append(sk)
    ws.skills.sort(key=lambda s: (s.priority, s.id))


def _load_tools(ws: Workspace, files: List[scanner.FoundFile]) -> None:
    for f in files:
        try:
            raw = jsonx.load(f.abs)
        except Exception as exc:                # noqa: BLE001
            ws._record_error("工具定义解析失败 %s: %s" % (f.rel, exc))
            continue
        items = _tool_items(raw)
        server = _server_name(raw, f.rel)
        for i, item in enumerate(items):
            try:
                spec = mcpspec.from_dict(item, server=server, source=f.rel)
            except Exception as exc:            # noqa: BLE001
                ws._record_error("工具定义第 %d 项无效 %s: %s" % (i + 1, f.rel, exc))
                continue
            ws.tools.append(spec)


def _tool_items(raw: Any) -> List[Dict[str, Any]]:
    """支持几种常见形状：
        [ {...}, {...} ]                  裸数组
        {"tools": [...]}                  MCP list 结果
        {"tools": {"name": {...}}}        以名字为键
    """
    if raw is None:
        return []
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if isinstance(raw, dict):
        inner = raw.get("tools", raw.get("functions", raw))
        if isinstance(inner, list):
            return [x for x in inner if isinstance(x, dict)]
        if isinstance(inner, dict):
            out = []
            for name, spec in inner.items():
                if isinstance(spec, dict):
                    item = dict(spec)
                    item.setdefault("name", name)
                    out.append(item)
            return out
    return []


def _server_name(raw: Any, rel: str) -> str:
    if isinstance(raw, dict):
        for key in ("server", "serverName", "name"):
            v = raw.get(key)
            if isinstance(v, str) and v:
                return v
    parent = paths.normalize(paths.normalize(rel) + "/..")
    base = parent.split("/")[-1] if parent not in (".", "") else ""
    return base or "default"
