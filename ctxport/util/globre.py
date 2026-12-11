"""globre：零依赖的 glob 匹配。

为什么不用 `fnmatch`：
  - `fnmatch` 的 `*` 会跨越 `/`，于是 `src/*.py` 会匹配到
    `src/a/b/c.py`。AGENTS.md 的 scope 一旦跨目录误匹配，
    子目录的规则会污染整棵子树——这是最难发现的配置错误之一。
  - `pathlib.PurePath.match` 反过来只匹配尾部，也不符合需求。
  - `**` 的语义各家不同，这里明确：`**` 只能作为完整路径段出现，
    表示「零个或多个目录」。

支持：
    *       段内任意字符（不跨 /）
    ?       段内单字符
    [abc]   字符类，支持 [!abc] 取反、[a-z] 区间
    **      整段通配（零或多级目录）
"""

from __future__ import annotations

import re
from typing import List, Optional

from ctxport.errors import ConfigSchemaError

_CACHE = {}


def to_regex(pattern: str) -> str:
    """把 glob 编译成正则串（带缓存）。"""
    cached = _CACHE.get(pattern)
    if cached is not None:
        return cached

    p = pattern.replace("\\", "/").strip()
    if p.startswith("./"):
        p = p[2:]
    if p.startswith("/"):
        p = p.lstrip("/")

    segs = p.split("/")
    parts: List[str] = []
    i = 0
    while i < len(segs):
        seg = segs[i]
        if seg == "**":
            # `a/**/b` 要能匹配 `a/b`，所以 `**` 后面紧跟 / 时整段做可选
            if i + 1 < len(segs):
                parts.append("(?:[^/]+/)*")
            else:
                parts.append(".*")
            i += 1
            continue

        parts.append(_seg_regex(seg))
        if i + 1 < len(segs):
            parts.append("/")
        i += 1

    out = "^" + "".join(parts) + "$"
    _CACHE[pattern] = out
    return out


def _seg_regex(seg: str) -> str:
    out: List[str] = []
    i = 0
    n = len(seg)
    while i < n:
        ch = seg[i]
        if ch == "*":
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        elif ch == "[":
            j = i + 1
            if j < n and seg[j] in "!^":
                j += 1
            if j < n and seg[j] == "]":
                j += 1
            while j < n and seg[j] != "]":
                j += 1
            if j >= n:
                raise ConfigSchemaError("glob 里的字符类未闭合: %r" % seg)
            inner = seg[i + 1:j]
            if inner[:1] in ("!", "^"):
                inner = "^" + inner[1:]
            out.append("[" + inner.replace("\\", "\\\\") + "]")
            i = j
        else:
            out.append(re.escape(ch))
        i += 1
    return "".join(out)


def matches(pattern: str, path: str) -> bool:
    """判断 path 是否命中 pattern（大小写敏感，与 git 一致）。"""
    norm = path.replace("\\", "/").lstrip("./") if path.startswith("./") else \
        path.replace("\\", "/")
    return re.match(to_regex(pattern), norm) is not None


def any_match(patterns: List[str], path: str) -> Optional[str]:
    """返回第一个命中的 pattern，没命中返回 None。"""
    for p in patterns:
        if matches(p, path):
            return p
    return None


def is_negated(pattern: str) -> bool:
    return pattern.startswith("!")


def apply_rules(patterns: List[str], path: str, initial: bool = False) -> bool:
    """按顺序应用 include/exclude 规则（后者覆盖前者，gitignore 语义）。

    `!foo` 表示排除。第一条命中就定调，但后面的规则仍可翻转，
    这样配置里可以写：
        - "docs/**"
        - "!docs/private/**"
    """
    state = initial
    for raw in patterns:
        p = raw.strip()
        if not p:
            continue
        neg = is_negated(p)
        if neg:
            p = p[1:].strip()
        if matches(p, path):
            state = not neg
    return state


def expand_star(pattern: str, candidates: List[str]) -> List[str]:
    """在候选清单里筛出命中项，保持原顺序。"""
    return [c for c in candidates if matches(pattern, c)]
