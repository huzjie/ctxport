"""JSON Schema 的轻量校验器。

不需要通用实现，只需要覆盖 MCP / OpenAI function calling 实际用到的子集：
    type / properties / required / items / enum / additionalProperties
    oneOf / anyOf / const / minimum / maximum / minLength / maxLength
    pattern（只用于 GATE 阶段的 hint 抽取）

定位：**给「工具定义本身」做 lint**，不是给业务数据做校验。
所以遇到不认识的 JSON Schema 关键字不报错——只会被忽略，
但会被 lint 记录下来，方便排查「为什么这个约束没生效」。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from ctxport.errors import SpecParseError

KNOWN_KEYWORDS = {
    "type", "properties", "required", "items", "enum", "const",
    "additionalProperties", "oneOf", "anyOf", "allOf", "not",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
    "minLength", "maxLength", "pattern", "format", "default",
    "description", "title", "examples", "minItems", "maxItems",
    "uniqueItems", "$ref", "$defs", "definitions", "nullable",
}

_JSON_TYPES = {"object", "array", "string", "number", "integer",
               "boolean", "null", "any"}


def lint(schema: Any, where: str = "schema") -> List[str]:
    """返回问题清单。空列表表示通过。"""
    problems: List[str] = []
    _lint(schema, where, problems, depth=0)
    return problems


def _lint(node: Any, where: str, out: List[str], depth: int) -> None:
    if depth > 16:
        out.append("%s: 嵌套超过 16 层，疑似递归未收敛" % where)
        return
    if not isinstance(node, dict):
        out.append("%s: 期望 object，实际 %s" % (where, type(node).__name__))
        return

    t = node.get("type")
    if t is not None:
        if isinstance(t, list):
            bad = [x for x in t if x not in _JSON_TYPES]
            if bad:
                out.append("%s.type 含非法值 %s" % (where, bad))
        elif t not in _JSON_TYPES:
            out.append("%s.type=%r 不是合法 JSON 类型" % (where, t))

    unknown = sorted(set(node) - KNOWN_KEYWORDS)
    for k in unknown:
        out.append("%s: 未识别的关键字 %r（会被忽略，约束可能没生效）"
                   % (where, k))

    props = node.get("properties")
    if props is not None:
        if not isinstance(props, dict):
            out.append("%s.properties 必须是 object" % where)
        else:
            for name, sub in props.items():
                _lint(sub, "%s.properties.%s" % (where, name), out, depth + 1)

    req = node.get("required")
    if req is not None:
        if not isinstance(req, list):
            out.append("%s.required 必须是数组" % where)
        else:
            # properties 缺省视为空对象：`{"required":["x"]}` 且没有 properties
            # 是最常见的写法错误，必须报出来而不是放过
            declared = props if isinstance(props, dict) else {}
            missing = [r for r in req if r not in declared]
            if missing:
                out.append("%s.required 含未定义属性 %s" % (where, missing))

    items = node.get("items")
    if items is not None:
        if isinstance(items, list):
            for i, sub in enumerate(items):
                _lint(sub, "%s.items[%d]" % (where, i), out, depth + 1)
        else:
            _lint(items, "%s.items" % where, out, depth + 1)

    enum = node.get("enum")
    if enum is not None and not isinstance(enum, list):
        out.append("%s.enum 必须是数组" % where)

    for key in ("oneOf", "anyOf", "allOf"):
        branch = node.get(key)
        if branch is None:
            continue
        if not isinstance(branch, list) or not branch:
            out.append("%s.%s 必须是非空数组" % (where, key))
            continue
        for i, sub in enumerate(branch):
            _lint(sub, "%s.%s[%d]" % (where, key, i), out, depth + 1)

    ap = node.get("additionalProperties")
    if ap is not None and not isinstance(ap, (bool, dict)):
        out.append("%s.additionalProperties 必须是 bool 或 schema" % where)

    pattern = node.get("pattern")
    if pattern is not None:
        try:
            re.compile(str(pattern))
        except re.error as exc:
            out.append("%s.pattern 不是合法正则: %s" % (where, exc))


def validate(value: Any, schema: Dict[str, Any], path: str = "$") -> List[str]:
    """校验数据，返回错误清单。"""
    errs: List[str] = []
    _validate(value, schema, path, errs, 0)
    return errs


def _type_ok(value: Any, t: str) -> bool:
    if t == "any":
        return True
    if t == "null":
        return value is None
    if t == "boolean":
        return isinstance(value, bool)
    if t == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if t == "string":
        return isinstance(value, str)
    if t == "array":
        return isinstance(value, list)
    if t == "object":
        return isinstance(value, dict)
    return True


def _validate(value: Any, schema: Any, path: str, errs: List[str],
              depth: int) -> None:
    if depth > 24:
        errs.append("%s: 校验深度超限" % path)
        return
    if not isinstance(schema, dict):
        return

    t = schema.get("type")
    if isinstance(t, list):
        if not any(_type_ok(value, x) for x in t):
            errs.append("%s: 类型应为 %s，实际 %s"
                        % (path, "/".join(map(str, t)), _tname(value)))
            return
    elif t and not _type_ok(value, str(t)):
        errs.append("%s: 类型应为 %s，实际 %s" % (path, t, _tname(value)))
        return

    if "const" in schema and value != schema["const"]:
        errs.append("%s: 应等于 %r" % (path, schema["const"]))

    if isinstance(schema.get("enum"), list) and value not in schema["enum"]:
        errs.append("%s: 应为枚举之一 %r" % (path, schema["enum"]))

    if isinstance(value, str):
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            errs.append("%s: 长度小于 %s" % (path, schema["minLength"]))
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            errs.append("%s: 长度大于 %s" % (path, schema["maxLength"]))
        if "pattern" in schema:
            try:
                if not re.search(str(schema["pattern"]), value):
                    errs.append("%s: 不匹配 pattern" % path)
            except re.error:
                pass

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errs.append("%s: 小于 minimum" % path)
        if "maximum" in schema and value > schema["maximum"]:
            errs.append("%s: 大于 maximum" % path)

    if isinstance(value, dict):
        props = schema.get("properties") or {}
        req = schema.get("required") or []
        for r in req:
            if r not in value:
                errs.append("%s: 缺少必需属性 %r" % (path, r))
        ap = schema.get("additionalProperties", True)
        for k, v in value.items():
            if k in props:
                _validate(v, props[k], "%s.%s" % (path, k), errs, depth + 1)
            elif ap is False:
                errs.append("%s: 不允许的属性 %r" % (path, k))
            elif isinstance(ap, dict):
                _validate(v, ap, "%s.%s" % (path, k), errs, depth + 1)

    if isinstance(value, list):
        items = schema.get("items")
        if isinstance(items, dict):
            for i, v in enumerate(value):
                _validate(v, items, "%s[%d]" % (path, i), errs, depth + 1)
        if "minItems" in schema and len(value) < int(schema["minItems"]):
            errs.append("%s: 元素少于 minItems" % path)
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            errs.append("%s: 元素多于 maxItems" % path)


def _tname(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def collect_refs(node: Any, out: Optional[List[str]] = None) -> List[str]:
    """收集 `$ref`。跨文件 $ref 在本项目里一律不支持（会显式报错）。"""
    if out is None:
        out = []
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            out.append(ref)
        for v in node.values():
            collect_refs(v, out)
    elif isinstance(node, list):
        for v in node:
            collect_refs(v, out)
    return out


def check_local_refs(schema: Dict[str, Any], where: str = "schema") -> List[str]:
    """`#/...` 形式的本地引用必须能在同一份文档里找到目标。"""
    problems: List[str] = []
    for ref in collect_refs(schema):
        if not ref.startswith("#/"):
            problems.append("%s: 跨文档 $ref 不支持: %s" % (where, ref))
            continue
        cur: Any = schema
        for part in ref[2:].split("/"):
            if not isinstance(cur, dict) or part not in cur:
                problems.append("%s: $ref 目标不存在: %s" % (where, ref))
                break
            cur = cur[part]
    return problems


def simplify(schema: Dict[str, Any], max_depth: int = 3) -> Dict[str, Any]:
    """把 schema 压成「给模型看的一句话」，用于 name_only 档位。"""
    t = schema.get("type")
    if t == "object":
        props = schema.get("properties") or {}
        keys = list(props)[:8]
        suffix = "…" if len(props) > 8 else ""
        return {"type": "object", "keys": keys, "keys_suffix": suffix}
    if t == "array":
        return {"type": "array",
                "items": simplify(schema.get("items") or {}, max_depth - 1)
                if max_depth > 0 else {}}
    out: Dict[str, Any] = {"type": t or "any"}
    if "enum" in schema:
        out["enum"] = schema["enum"][:10]
    return out


def require_object(schema: Any, where: str) -> Dict[str, Any]:
    if not isinstance(schema, dict):
        raise SpecParseError("%s 必须是 object" % where)
    return schema


def signature(schema: Dict[str, Any]) -> Tuple[str, ...]:
    """参数名签名。用于判断两个同名工具是不是偷偷改了 schema。"""
    props = schema.get("properties") or {}
    return tuple(sorted(str(k) for k in props))
