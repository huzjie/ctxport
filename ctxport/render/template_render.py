"""上下文模板渲染。

模板是「最终产物的骨架」，变量由编译阶段注入。
刻意支持两种使用方式：

  A. 不用模板（templates.entry 不存在时）
     内建顺序拼接，保证零配置可跑

  B. 用模板（默认提供一份）
     模板里可以精细控制顺序、加固定提示词、做条件区块

模板里可用的变量（全部由 compiler 注入，不需要用户自己算）：
    {{budget.*}}        预算数字
    {{workspace.*}}     工作区信息
    {{layers.agents}}   AGENTS 渲染结果
    {{layers.skills}}   技能索引渲染结果
    {{layers.tools}}    工具渲染结果
    {{layers.files}}    文件渲染结果
    {{skills.count}}    技能数量
    {{stats.*}}         统计
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from ctxport.errors import ConfigNotFound, TemplateError
from ctxport.util import template, tokencount


def resolve_entry(root: str, cfg: Dict[str, Any]) -> Optional[str]:
    t = cfg.get("templates") or {}
    rel = os.path.join(str(t.get("root") or "templates"),
                       str(t.get("entry") or "agent-context.md"))
    path = os.path.join(root, rel)
    return path if os.path.isfile(path) else None


def load_entry(root: str, cfg: Dict[str, Any]) -> Optional[str]:
    path = resolve_entry(root, cfg)
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError as exc:
        raise TemplateError("模板读取失败: %s" % exc, path=path) from None


def check(root: str, cfg: Dict[str, Any]) -> List[str]:
    """模板 lint：未闭合区块、非法表达式、引用了未知变量。"""
    text = load_entry(root, cfg)
    if text is None:
        return []

    problems = template.validate_template(text)
    known = {
        "budget", "workspace", "layers", "skills", "tools", "files",
        "stats", "capabilities", "gate", "meta", "version", "profile",
        "degraded", "warnings", "index", "chain", "rules",
    }
    for name in template.top_level_vars(text):
        head = name.split(".")[0]
        if head not in known:
            problems.append("模板引用了未知变量: {{%s}}" % name)
    return problems


def build_context(cfg: Dict[str, Any], parts: Dict[str, Any],
                  stats: Dict[str, Any]) -> Dict[str, Any]:
    """把编译器产出的各层渲染结果打包成模板变量。"""
    tv = cfg.get("templates") or {}
    ctx: Dict[str, Any] = {
        "budget": parts.get("budget") or {},
        "workspace": parts.get("workspace") or {},
        "layers": {
            "agents": parts.get("agents", ""),
            "skills": parts.get("skills", ""),
            "tools": parts.get("tools", ""),
            "files": parts.get("files", ""),
        },
        "skills": {"count": (stats.get("skills") or {}).get("count", 0)},
        "tools": {"count": (stats.get("tools") or {}).get("count", 0)},
        "files": {"count": (stats.get("files") or {}).get("count", 0)},
        "stats": stats,
        "capabilities": parts.get("capabilities") or {},
        "gate": parts.get("gate") or {},
        "degraded": parts.get("degraded") or [],
        "warnings": parts.get("warnings") or [],
        "meta": parts.get("meta") or {},
        "version": parts.get("version", ""),
        "profile": parts.get("profile", ""),
        "index": parts.get("index") or {},
        "chain": parts.get("chain") or [],
        "rules": parts.get("rules") or {},
    }

    # 用户自定义变量最后注入，允许覆盖（显式压过默认是合理预期）
    user_vars = tv.get("variables") or {}
    for k, v in user_vars.items():
        if not isinstance(k, str):
            continue
        if k in ctx and isinstance(ctx[k], dict) and isinstance(v, dict):
            ctx[k] = {**ctx[k], **v}
        else:
            ctx[k] = v
    return ctx


def render(root: str, cfg: Dict[str, Any], parts: Dict[str, Any],
           stats: Dict[str, Any]) -> str:
    """渲染最终文本。没有模板时走内建拼接。"""
    tv = cfg.get("templates") or {}
    strict = bool(tv.get("strict"))
    ctx = build_context(cfg, parts, stats)

    text = load_entry(root, cfg)
    if text is None:
        text = builtin_scaffold(cfg)

    res = template.render_deep(text, ctx, strict=strict)
    if res.unresolved and strict:
        raise TemplateError("模板有未解析变量: %s"
                            % ", ".join(sorted(set(res.unresolved))))
    return _finish(res.text, cfg)


def builtin_scaffold(cfg: Dict[str, Any]) -> str:
    """零配置时的默认骨架。

    顺序固定为 header -> agents -> skills -> tools -> files -> footer。
    每一层前面加分隔线，方便模型分辨「这一段结束了」。
    """
    layers = cfg.get("layers") or ["agents", "skills", "tools", "files"]
    blocks: List[str] = ["{{index}}"]
    titles = {
        "agents": "规则（AGENTS.md 继承链）",
        "skills": "技能索引",
        "tools": "可用工具",
        "files": "附加上下文",
    }
    for name in layers:
        blocks.append("---\n\n## %s\n\n{{layers.%s}}" % (titles.get(name, name),
                                                        name))
    return "\n".join(blocks) + "\n"


def _finish(text: str, cfg: Dict[str, Any]) -> str:
    """收尾：统一换行、去尾部空白、加 footer。"""
    out = text
    eol = (cfg.get("output") or {}).get("eol", "\n")
    if eol != "\n":
        out = out.replace("\r\n", "\n").replace("\n", eol)

    # 连续三个以上空行压成两个（Markdown 里超过两个空行没有语义，
    # 但会实实在在占 token）
    while "\n\n\n\n" in out:
        out = out.replace("\n\n\n\n", "\n\n\n")

    if not out.endswith(("\n", "\r\n")):
        out += eol
    return out


def cost_estimate(parts: Dict[str, Any], stats: Dict[str, Any]) -> Dict[str, int]:
    return {
        "agents": tokencount.estimate(parts.get("agents", "")),
        "skills": tokencount.estimate(parts.get("skills", "")),
        "tools": tokencount.estimate(parts.get("tools", "")),
        "files": tokencount.estimate(parts.get("files", "")),
        "total": sum(tokencount.estimate(parts.get(k, "")) for k in
                     ("agents", "skills", "tools", "files")),
    }


def require_entry(root: str, cfg: Dict[str, Any]) -> str:
    text = load_entry(root, cfg)
    if text is None:
        raise ConfigNotFound("找不到模板 %s/%s"
                             % ((cfg["templates"] or {}).get("root"),
                                (cfg["templates"] or {}).get("entry")),
                             root=root)
    return text
