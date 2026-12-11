"""工具层与规则层渲染。

工具清单的渲染有个反直觉的点：**加粗的不该是工具名，而是必填参数**。
实测中模型调用失败的主要原因是漏参，而不是选错工具。
所以在 brief 档位里，`required` 用 `*` 前缀标出来，可选参数只留类型。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List

from ctxport.parser import mcpspec
from ctxport.util import tokencount


def render_tools(tools: Iterable[Any], detail: str = "brief",
                 base_path: str = "") -> str:
    specs = list(tools)
    if not specs:
        return "_（本次没有可用工具）_\n"

    chunks: List[str] = []
    current_server = None

    for t in sorted(specs, key=lambda x: (getattr(x, "server", ""),
                                          getattr(x, "name", ""))):
        server = getattr(t, "server", "") or "default"
        if server != current_server:
            chunks.append("\n**%s**\n" % server)
            current_server = server

        name = getattr(t, "name", "")
        desc = getattr(t, "description", "") or ""

        if detail == "name_only":
            chunks.append("- `%s` — %s" % (name, mcpspec.first_sentence(desc, 100)))
            continue

        chunks.append("- `%s` — %s" % (name, mcpspec.first_sentence(desc, 200)))

        props = getattr(t, "properties", {}) or {}
        required = set(getattr(t, "required", []) or [])
        if props:
            parts: List[str] = []
            for pname in props:
                spec = props[pname] if isinstance(props[pname], dict) else {}
                ptype = str(spec.get("type") or "any")
                if pname in required:
                    parts.append("*%s:%s" % (pname, ptype))
                else:
                    parts.append("%s?:%s" % (pname, ptype))
            chunks.append("   参数: " + ", ".join(parts))
        else:
            chunks.append("   参数: 无")

    head = ("工具清单（`*` 表示必填；调用时不要漏掉必填参数）：\n")
    return head + "\n".join(chunks) + "\n"


def render_rules(docs: Iterable[Any], include_body: bool = True,
                 base_path: str = "") -> str:
    """AGENTS.md 继承链渲染：规则表 + 正文。"""
    items = list(docs)
    if not items:
        return ""

    chunks: List[str] = []
    merged: Dict[str, Any] = {}
    for d in items:
        merged.update(getattr(d, "rules", {}) or {})

    if merged:
        chunks.append("生效中的规则（后者覆盖前者）：\n")
        for k in sorted(merged):
            chunks.append("- `%s` = `%s`" % (k, merged[k]))

    if include_body:
        for d in reversed(items):
            body = (getattr(d, "body", "") or "").strip()
            if not body:
                continue
            chunks.append("\n<!-- 来源: %s%s -->\n%s"
                          % (base_path, getattr(d, "rel_path", ""), body))
    return "\n".join(chunks) + "\n" if chunks else ""


def render_chain_summary(docs: Iterable[Any], base_path: str = "") -> str:
    """只有链没有正文时（include_body=false）的紧凑表示。"""
    items = list(docs)
    if not items:
        return ""
    lines = ["AGENTS.md 继承链（近 -> 远）:"]
    for d in reversed(items):
        rules = getattr(d, "rules", {}) or {}
        keys = ", ".join(sorted(rules)) or "-"
        lines.append("  - %s%s  规则: %s" % (base_path, getattr(d, "rel_path", ""),
                                            keys))
    return "\n".join(lines) + "\n"


def render_files(files: List[Dict[str, Any]], base_path: str = "") -> str:
    """显式引用的文件块。"""
    if not files:
        return ""
    chunks: List[str] = ["附加上下文文件：\n"]
    for f in files:
        path = f.get("path", "")
        content = f.get("content", "")
        lang = f.get("lang", "")
        truncated = f.get("truncated", False)
        note = "（已截断）" if truncated else ""
        chunks.append("#### %s%s%s\n```%s\n%s\n```\n"
                      % (base_path, path, note, lang, content.rstrip()))
    return "\n".join(chunks)


def title(text: str, level: int = 2) -> str:
    hashes = "#" * max(1, min(6, level))
    return "%s %s\n" % (hashes, text)


def hr() -> str:
    return "\n---\n"


def cost(text: str) -> int:
    return tokencount.estimate(text)
