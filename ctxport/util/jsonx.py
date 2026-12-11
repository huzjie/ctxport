"""宽松 JSON 解析器。

用途：给人手写的 JSONC（带注释、尾逗号）以及 MCP 工具 schema 用。
标准库 `json` 在这两种输入上直接抛错，而配置文件里留注释是刚需。

不改成「先正则删注释再 json.loads」的原因：
删注释的正则会把字符串里的 `//`（比如 `"pattern": "https?://..."`）
一起删掉，导致 pattern 悄悄变形。这里用真正的词法扫描。
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

from ctxport.errors import SpecParseError


def loads(text: str, allow_comments: bool = True,
          allow_trailing: bool = True) -> Any:
    """解析宽松 JSON。"""
    cleaned = _strip(text) if allow_comments else text
    if allow_trailing:
        cleaned = _drop_trailing_commas(cleaned)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as exc:
        # 把行号换算成原文的行，方便报错
        raise SpecParseError(
            "JSON 解析失败（清洗后第 %d 行第 %d 列）：%s"
            % (exc.lineno, exc.colno, exc.msg)) from None


def load(path: str) -> Any:
    with open(path, encoding="utf-8") as f:
        return loads(f.read())


def _strip(text: str) -> str:
    """去 `//` 与 `/* */` 注释，保留换行以维持行号。"""
    out: List[str] = []
    i = 0
    n = len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue

        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "/":
                while i < n and text[i] != "\n":
                    i += 1
                continue
            if nxt == "*":
                i += 2
                while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                    if text[i] == "\n":
                        out.append("\n")
                    i += 1
                i += 2
                continue

        out.append(ch)
        i += 1
    return "".join(out)


def _drop_trailing_commas(text: str) -> str:
    """删掉 `,]` 与 `,}` 里的逗号，字符串内不动。"""
    out: List[str] = []
    in_str = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "]}":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def dumps_stable(value: Any, indent: int = 2) -> str:
    """稳定序列化：键排序、无空格抖动。用于生成可 diff 的产物。"""
    return json.dumps(value, ensure_ascii=False, indent=indent,
                      sort_keys=True, separators=(",", ": "))


def type_name(value: Any) -> str:
    """JSON 类型名。注意 bool 是 int 的子类，必须排在前面判。"""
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
    return "unknown"


def dig(value: Any, dotted: str, default: Any = None) -> Any:
    """按 `a.b.c` 取值，中间缺失返回 default。"""
    cur = value
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def ensure_map(value: Any, where: str) -> Dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise SpecParseError("%s 应为 object，实际是 %s" % (where, type_name(value)))
    return value
