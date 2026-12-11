"""路径处理。

为什么不用 `os.path.normpath` 就完事：
  上下文装载器的安全边界是「不许读到 workspace 外面去」。
  `normpath` 会保留 `..`（它只做字面折叠，`a/../../b` 变成 `../b` 就停了），
  所以必须自己实现一遍「词法归一 + 前缀判定」，并且在 **解析符号链接之前**
  和 **之后** 各判一次——只判一次会出现「符号链接指到外面」的绕过。
"""

from __future__ import annotations

import os
import posixpath
from typing import List, Optional, Tuple


def normalize(path: str) -> str:
    """把路径词法归一，输出 POSIX 风格。

    规则：
      - 反斜杠统一成正斜杠（Windows 输入）
      - 折叠 `.`，消解 `..`（无法消解的保留在前面）
      - 保留是否以 `/` 开头
    """
    if not path:
        return "."
    p = path.replace("\\", "/")
    absolute = p.startswith("/")
    parts: List[str] = []
    for seg in p.split("/"):
        if seg == "" or seg == ".":
            continue
        if seg == "..":
            if parts and parts[-1] != "..":
                parts.pop()
            elif not absolute:
                parts.append("..")
            # 绝对路径上的 `..` 直接吃掉（/.. == /）
            continue
        parts.append(seg)
    body = "/".join(parts)
    if absolute:
        return "/" + body if body else "/"
    return body or "."


def join(*parts: str) -> str:
    """用 / 连接并归一。"""
    filtered = [p for p in parts if p not in ("", ".")]
    if not filtered:
        return "."
    return normalize(posixpath.join(*[p.replace("\\", "/") for p in filtered]))


def is_within(root: str, candidate: str) -> bool:
    """candidate 是否在 root 之内（含相等）。

    纯词法判断：要求两者同为绝对或同为相对，再比前缀。
    前缀比较必须按「路径段」而不是字符串，否则 `/a/bc` 会被判成在 `/a/b` 内。
    """
    r = normalize(root)
    c = normalize(candidate)
    if r == c:
        return True
    if (r.startswith("/")) != (c.startswith("/")):
        return False
    if r == "/":
        return c.startswith("/")
    return c.startswith(r + "/")


def safe_resolve(root: str, relative: str) -> Optional[str]:
    """在 root 下解析相对路径；越界返回 None。

    两道关：词法归一后判一次，跟随符号链接的真实路径再判一次。
    """
    if os.path.isabs(relative) or relative.startswith(("/", "\\")):
        return None
    lexical = join(root, relative)
    if not is_within(root, lexical):
        return None

    real_root = os.path.realpath(root)
    real_target = os.path.realpath(lexical)
    if not is_within(real_root, real_target):
        return None
    return lexical


def relpath(root: str, path: str) -> str:
    """相对路径，POSIX 风格。

    两个调用方给的可能是「一个绝对一个相对」，也可能是 Windows 反斜杠，
    甚至 8.3 短名（`ADMINI~1`）。所以：
      1. 各自动 abspath + normalize
      2. 若 root 是 "." 且 path 不是绝对路径，说明调用方已经给的是相对路径，
         直接返回，避免被 abspath 扩成绝对路径
    """
    if root in (".", "") and not os.path.isabs(path):
        return normalize(path)

    root_n = normalize(os.path.abspath(root))
    path_n = normalize(os.path.abspath(path))
    if not is_within(root_n, path_n) or root_n == path_n:
        return path_n
    return path_n[len(root_n) + 1:] if root_n != "/" else path_n[1:]


def split_ext(name: str) -> Tuple[str, str]:
    """拆扩展名，只认最后一段。`.gitignore` 这类点开头文件视为无扩展名。"""
    base = posixpath.basename(name)
    if base.startswith(".") and base.count(".") == 1:
        return base, ""
    stem, ext = posixpath.splitext(base)
    return stem, ext.lower()


def stem_of(name: str) -> str:
    return split_ext(name)[0]


def is_hidden(name: str) -> bool:
    return name.startswith(".") and name not in (".", "..")


def ancestors(path: str) -> List[str]:
    """从当前目录一路到根，不含自身。

    AGENTS.md 的继承语义是「就近覆盖祖先」，
    所以需要按「近 -> 远」的顺序拿到祖先清单。
    """
    p = normalize(path)
    out: List[str] = []
    while p not in (".", "/", ""):
        p = posixpath.dirname(p)
        if not p:
            break
        out.append(p)
        if p == "/":
            break
    return out
