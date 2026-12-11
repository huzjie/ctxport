"""单文件范围请求解析。

上下文对 agent 的价值和「给了多少」关系不大，和「给了什么」关系极大。
把 200 行文件整段塞进去，模型得自己找重点；给 `12-48` 这种精确窗口，
模型直接进入工作状态。

语法（刻意做得和 sed / VS Code 一致，降低学习成本）：
    path                全文
    path:10-40          第 10..40 行（1 基，含两端）
    path:10-            从第 10 行到结尾
    path:-40            前 40 行
    path:10-40@db.py    同一窗口但以 db.py 作为显示名（多窗口时用）
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple

from ctxport.errors import SourceError

_SPEC_RE = re.compile(r"^(?P<path>[^:]+?)"
                      r"(?::(?P<a>\d*)(?:-(?P<b>\d*))?"
                      r"(?:@(?P<alias>[^:]+))?)?$")


class RangeSpec:
    __slots__ = ("path", "start", "end", "alias")

    def __init__(self, path: str, start: Optional[int] = None,
                 end: Optional[int] = None, alias: str = "") -> None:
        self.path = path
        self.start = start
        self.end = end
        self.alias = alias

    @property
    def is_full(self) -> bool:
        return self.start is None and self.end is None

    def display(self) -> str:
        if self.alias:
            return self.alias
        if self.is_full:
            return self.path
        a = self.start if self.start is not None else 1
        b = self.end if self.end is not None else "EOF"
        return "%s:%s-%s" % (self.path, a, b)

    def to_dict(self) -> Dict[str, Any]:
        return {"path": self.path, "start": self.start, "end": self.end,
                "alias": self.alias}

    def __repr__(self) -> str:      # pragma: no cover
        return "<Range %s>" % self.display()


def parse(spec: str) -> RangeSpec:
    """解析一条范围声明。格式错误直接抛错——静默当成全文会白烧预算。"""
    raw = spec.strip()
    if not raw:
        raise SourceError("空的范围声明")

    m = _SPEC_RE.match(raw)
    if not m:
        raise SourceError("无法解析范围声明: %r（应为 path 或 path:10-40）" % spec)

    path = m.group("path").strip()
    a_text = m.group("a")
    b_text = m.group("b")
    alias = (m.group("alias") or "").strip()

    if path == "" :
        raise SourceError("范围声明缺少路径: %r" % spec)

    start: Optional[int] = None
    end: Optional[int] = None

    if a_text is not None and a_text != "":
        start = int(a_text)
    if b_text is not None and b_text != "":
        end = int(b_text)

    # `path:30` 这种没写 `-` 的形式，正则让 a=30 b=None，
    # 语义上应该是「第 30 行到结尾」，而不是「全文」
    if start is not None and start < 1:
        raise SourceError("行号从 1 开始，%r 非法" % spec)
    if end is not None and end < 1:
        raise SourceError("行号从 1 开始，%r 非法" % spec)
    if start is not None and end is not None and end < start:
        raise SourceError("结束行小于起始行: %r" % spec)

    return RangeSpec(path, start, end, alias)


def parse_many(specs: str) -> list:
    """逗号分隔的多条（路径里带逗号的情况不支持，明确写死）。"""
    out = []
    for part in specs.split(","):
        p = part.strip()
        if p:
            out.append(parse(p))
    return out


def slice_lines(text: str, start: Optional[int],
                end: Optional[int]) -> Tuple[str, Dict[str, Any]]:
    """按 1 基行号切片，返回 (内容, 元信息)。"""
    if text == "":
        return "", {"lines": 0, "start": 1, "end": 0, "omitted": 0,
                    "truncated": False}

    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    total = len(lines)

    s = 1 if start is None else max(1, start)
    e = total if end is None else min(total, end)

    if s > total:
        return "", {"lines": total, "start": s, "end": e, "omitted": total,
                    "truncated": True, "note": "起始行超出文件长度"}

    chunk = lines[s - 1:e]
    body = "\n".join(chunk)
    if e < total or s > 1:
        body += "\n"

    return body, {
        "lines": total,
        "start": s,
        "end": e,
        "omitted": total - (e - s + 1),
        "truncated": (e < total) or (s > 1),
    }


def render_header(spec: RangeSpec, meta: Dict[str, Any]) -> str:
    if spec.is_full:
        return "#### %s（%d 行）\n" % (spec.path, meta.get("lines", 0))
    return ("#### %s（第 %d-%d 行，共 %d 行%s）\n"
            % (spec.path, meta.get("start", 0), meta.get("end", 0),
               meta.get("lines", 0),
               "，已省略 %d 行" % meta["omitted"] if meta.get("omitted") else ""))


def validate(spec: RangeSpec, allowed_ext: Tuple[str, ...] = ()) -> None:
    if allowed_ext and not spec.path.lower().endswith(allowed_ext):
        raise SourceError("文件类型不在允许列表: %s" % spec.path)
    if ".." in spec.path.split("/"):
        raise SourceError("范围声明不允许 `..`: %s" % spec.path)
