"""终端输出小工具：颜色、表格、进度。

颜色只在 TTY 且没有 NO_COLOR 环境变量时启用。
这一步不做「美化优先」的取舍——日志进了 CI 之后带 ANSI 码会破坏 grep。
"""

from __future__ import annotations

import os
import sys
from typing import Any, Dict, Iterable, List, Sequence, Tuple

_CODES = {
    "reset": "\033[0m", "bold": "\033[1m", "dim": "\033[2m",
    "red": "\033[31m", "green": "\033[32m", "yellow": "\033[33m",
    "blue": "\033[34m", "magenta": "\033[35m", "cyan": "\033[36m",
    "gray": "\033[90m",
}


def _enabled() -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("CTXPORT_COLOR") == "always":
        return True
    try:
        return sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def paint(text: str, *styles: str) -> str:
    if not styles or not _enabled():
        return text
    prefix = "".join(_CODES.get(s, "") for s in styles)
    return prefix + text + _CODES["reset"]


def ok(text: str) -> str:
    return paint(text, "green")


def warn(text: str) -> str:
    return paint(text, "yellow")


def err(text: str) -> str:
    return paint(text, "red")


def dim(text: str) -> str:
    return paint(text, "dim")


def bold(text: str) -> str:
    return paint(text, "bold")


def sym(name: str) -> str:
    """符号表。Windows 老终端不支持 ✓ 时降级成 ASCII。"""
    if os.environ.get("CTXPORT_ASCII"):
        return {"ok": "[OK]", "fail": "[X]", "warn": "[!]", "info": "[i]"}[name]
    return {"ok": "✓", "fail": "✗", "warn": "!", "info": "i"}[name]


def width_of(text: str) -> int:
    """按终端宽度算显示长度：CJK 算 2。"""
    n = 0
    for ch in text:
        n += 2 if ord(ch) > 0x2E7F else 1
    return n


def pad(text: str, width: int, align: str = "left") -> str:
    gap = max(0, width - width_of(text))
    if align == "right":
        return " " * gap + text
    return text + " " * gap


def table(rows: Sequence[Sequence[str]], headers: Sequence[str],
          aligns: Sequence[str] = ()) -> List[str]:
    """极简表格。空行自动省掉分隔线。"""
    if not rows:
        return ["(空)"]
    widths = [width_of(str(h)) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            if i < len(widths):
                widths[i] = max(widths[i], width_of(str(cell)))

    aligns = list(aligns) + ["left"] * (len(widths) - len(aligns))
    out = ["  ".join(pad(str(h), widths[i]) for i, h in enumerate(headers))]
    out.append("  ".join("-" * w for w in widths))
    for row in rows:
        out.append("  ".join(
            pad(str(c), widths[i], aligns[i] if i < len(aligns) else "left")
            for i, c in enumerate(row)))
    return out


def kv(pairs: Iterable[Tuple[str, Any]], sep: str = ": ") -> List[str]:
    items = [(str(k), str(v)) for k, v in pairs]
    if not items:
        return []
    w = max(width_of(k) for k, _ in items)
    return ["%s%s%s" % (pad(k, w), sep, v) for k, v in items]


def section(title: str) -> str:
    return "\n" + bold(title) + "\n" + "-" * max(8, width_of(title))


def bullet(text: str, level: int = 0) -> str:
    return "  " * level + "• " + text


def bar(value: int, total: int, width: int = 24,
        fill: str = "#", empty: str = ".") -> str:
    if total <= 0:
        return empty * width
    ratio = max(0.0, min(1.0, value / float(total)))
    n = int(round(ratio * width))
    return fill * n + empty * (width - n)


def human_bytes(n: int) -> str:
    units = ["B", "KB", "MB", "GB"]
    v = float(n)
    for u in units:
        if v < 1024 or u == units[-1]:
            return "%.1f %s" % (v, u) if u != "B" else "%d B" % int(v)
        v /= 1024.0
    return "%d B" % n


def pct(a: int, b: int) -> str:
    if b <= 0:
        return "-"
    return "%.1f%%" % (100.0 * a / b)


class Progress:
    """逐行进度，只在 TTY 上覆盖写。CI 里退化成逐行打印。"""

    def __init__(self, total: int, label: str = "") -> None:
        self.total = total
        self.label = label
        self.i = 0

    def step(self, msg: str = "") -> None:
        self.i += 1
        if not _enabled():
            return
        line = "%s [%s] %d/%d %s" % (self.label, bar(self.i, self.total, 20),
                                     self.i, self.total, msg)
        sys.stdout.write("\r" + line[:120].ljust(120))
        sys.stdout.flush()

    def done(self) -> None:
        if _enabled():
            sys.stdout.write("\r" + " " * 120 + "\r")
            sys.stdout.flush()


def rule(n: int = 60, ch: str = "-") -> str:
    return ch * n


def tree(nodes: List[Dict[str, Any]], prefix: str = "") -> List[str]:
    """把 [{name, children}] 渲染成树形。"""
    out: List[str] = []
    for i, node in enumerate(nodes):
        last = i == len(nodes) - 1
        out.append(prefix + ("`- " if last else "|- ") + str(node.get("name", "")))
        kids = node.get("children") or []
        if kids:
            out.extend(tree(kids, prefix + ("   " if last else "|  ")))
    return out
