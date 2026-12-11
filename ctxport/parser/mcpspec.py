"""MCP 工具定义（tool schema）的裁剪与归一。

为什么这一步是必需的：
  每个 MCP server 在连接建立时都会把完整 tool schema 塞进系统提示。
  挂 5 组 server（GitHub / Slack / Notion / DB / 监控），
  光工具定义就 2~4 万 token，而且这些 token 每轮都要重算。

裁剪分三档（对应配置里的 `detail`）：
  full      原样保留 description + 全部参数
  brief     丢掉参数级 description，只留参数名 + 类型 + required
  name_only 只剩 name / description 首句

注意：`parameters` 里 `required` 数组不能裁——它是模型判断
「哪些参数必须给」的唯一依据，裁掉会让工具调用频繁缺参。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from ctxport.errors import SpecParseError
from ctxport.util import jsonx

DETAIL_LEVELS = ("full", "brief", "name_only")
_SENTENCE_END = re.compile(r"[。.!?！？\n]")


class ToolSpec:
    __slots__ = ("name", "description", "parameters", "server", "raw_size",
                 "tags", "deprecated", "source")

    def __init__(self, name: str, description: str = "",
                 parameters: Optional[Dict[str, Any]] = None,
                 server: str = "", tags: Optional[List[str]] = None,
                 deprecated: bool = False, source: str = "") -> None:
        self.name = name
        self.description = description or ""
        self.parameters = parameters if isinstance(parameters, dict) else {
            "type": "object", "properties": {}}
        self.server = server or "default"
        self.tags = list(tags or [])
        self.deprecated = deprecated
        self.source = source
        self.raw_size = len(self.description)

    @property
    def required(self) -> List[str]:
        r = self.parameters.get("required")
        return [str(x) for x in r] if isinstance(r, list) else []

    @property
    def properties(self) -> Dict[str, Any]:
        p = self.parameters.get("properties")
        return p if isinstance(p, dict) else {}

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
            "server": self.server,
            "tags": list(self.tags),
            "deprecated": self.deprecated,
        }

    def __repr__(self) -> str:  # pragma: no cover
        return "<ToolSpec %s/%s props=%d>" % (
            self.server, self.name, len(self.properties))


def from_dict(obj: Dict[str, Any], server: str = "",
              source: str = "") -> ToolSpec:
    """接受三种常见包装：
        {"name":..,"description":..,"inputSchema":{..}}   MCP 原生
        {"name":..,"description":..,"parameters":{..}}     OpenAI function
        {"function": {"name":.., ...}}                      OpenAI tools[]
    """
    if not isinstance(obj, dict):
        raise SpecParseError("tool 定义必须是 object，实际是 %s"
                             % jsonx.type_name(obj))

    if "function" in obj and isinstance(obj["function"], dict):
        obj = obj["function"]

    name = obj.get("name") or obj.get("id")
    if not name:
        raise SpecParseError("tool 定义缺少 name")
    if not re.match(r"^[A-Za-z0-9_.\-]{1,128}$", str(name)):
        raise SpecParseError("tool name 含非法字符: %r" % name)

    params = obj.get("inputSchema") or obj.get("parameters") or \
        obj.get("input_schema")
    if params is not None and not isinstance(params, dict):
        raise SpecParseError("tool %s 的 parameters 不是 object" % name)

    return ToolSpec(
        name=str(name),
        description=str(obj.get("description") or ""),
        parameters=params,
        server=str(server or obj.get("server") or "default"),
        tags=[str(t) for t in (obj.get("tags") or [])],
        deprecated=bool(obj.get("deprecated") or False),
        source=source,
    )


def canonical(tool: ToolSpec) -> Dict[str, Any]:
    """归一化：所有属性都变成 object + 显式 required。

    很多手写 schema 会写 `{"properties": {"q": {"type":"string"}}}` 却漏了
    `"type": "object"`，不同模型对此容错不一，统一补齐更稳。
    """
    params = dict(tool.parameters or {})
    params.setdefault("type", "object")
    if params.get("type") != "object":
        raise SpecParseError("tool %s 的根参数类型不是 object" % tool.name)
    params.setdefault("properties", {})
    params.setdefault("required", [])
    if not isinstance(params["required"], list):
        raise SpecParseError("tool %s 的 required 不是数组" % tool.name)
    # required 里出现不存在的属性 -> 模型会一直尝试传一个不存在的参数
    missing = [r for r in params["required"] if r not in params["properties"]]
    if missing:
        raise SpecParseError(
            "tool %s 的 required 引用了不存在的属性: %s"
            % (tool.name, ", ".join(missing)))

    out = tool.to_dict()
    out["parameters"] = params
    return out


def shrink(tool: ToolSpec, detail: str = "brief") -> Dict[str, Any]:
    """按 detail 档位裁剪，返回可直接序列化的 dict。"""
    if detail not in DETAIL_LEVELS:
        raise SpecParseError("未知 detail 档位: %r（可选 %s）"
                             % (detail, "/".join(DETAIL_LEVELS)))

    base = canonical(tool)

    if detail == "full":
        return base

    if detail == "name_only":
        return {
            "name": tool.name,
            "description": first_sentence(tool.description, 120),
            "server": tool.server,
        }

    # brief：保留参数结构，但参数级描述压成首句
    props: Dict[str, Any] = {}
    for pname, pspec in list(tool.properties.items()):
        if not isinstance(pspec, dict):
            props[pname] = {"type": "string"}
            continue
        kept: Dict[str, Any] = {}
        for key in ("type", "enum", "items", "default"):
            if key in pspec:
                kept[key] = pspec[key]
        desc = pspec.get("description")
        if desc:
            kept["description"] = first_sentence(str(desc), 80)
        if "properties" in pspec and isinstance(pspec["properties"], dict):
            # 嵌套对象不再往下裁（裁了模型就不知道该传什么键）
            kept["properties"] = pspec["properties"]
            if "required" in pspec:
                kept["required"] = pspec["required"]
        props[pname] = kept

    return {
        "name": tool.name,
        "description": first_sentence(tool.description, 240),
        "parameters": {
            "type": "object",
            "properties": props,
            "required": tool.required,
        },
        "server": tool.server,
    }


def first_sentence(text: str, limit: int = 200) -> str:
    """取首句，超长截断并加省略号。"""
    s = " ".join((text or "").split())
    if not s:
        return ""
    m = _SENTENCE_END.search(s)
    if m and 0 < m.start() < limit:
        s = s[:m.start()].strip()
    if len(s) > limit:
        s = s[:limit - 1].rstrip() + "…"
    return s


def estimate_savings(tools: List[ToolSpec], detail: str) -> Dict[str, Any]:
    """估算裁剪省下多少字符。给 `ctxport tools` 命令用。"""
    from ctxport.util import jsonx as _jsonx
    before = 0
    after = 0
    for t in tools:
        before += len(_jsonx.dumps_stable(canonical(t)))
        after += len(_jsonx.dumps_stable(shrink(t, detail)))
    pct = 0.0 if before == 0 else round(100.0 * (before - after) / before, 1)
    return {"tools": len(tools), "before_chars": before,
            "after_chars": after, "saved_percent": pct}


def dedupe(tools: List[ToolSpec]) -> List[ToolSpec]:
    """同名工具去重，后来的覆盖先来的（后加载的 server 优先）。

    重复定义会让模型在两个几乎一样的工具间摇摆，
    这是「工具调用不稳定」最常见的成因之一。
    """
    order: List[str] = []
    index: Dict[str, ToolSpec] = {}
    for t in tools:
        if t.name not in index:
            order.append(t.name)
        index[t.name] = t
    return [index[n] for n in order]


def conflicts(tools: List[ToolSpec]) -> List[Dict[str, Any]]:
    """名字相同但 schema 不同 —— 必须暴露出来。"""
    buckets: Dict[str, List[ToolSpec]] = {}
    for t in tools:
        buckets.setdefault(t.name, []).append(t)
    out = []
    for name in sorted(buckets):
        group = buckets[name]
        if len(group) < 2:
            continue
        sigs = {tuple(sorted(canonical(g)["parameters"].get("properties", {})))
                for g in group}
        if len(sigs) > 1:
            out.append({
                "name": name,
                "servers": [g.server for g in group],
                "signatures": [list(s) for s in sorted(sigs)],
            })
    return out
