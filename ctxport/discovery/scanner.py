"""文件发现：在 workspace 里找出 AGENTS.md / SKILL.md / mcp.json。

设计取舍：
  - **不用 os.walk**。`os.walk` 没有「深度上限」也没有「忽略目录」
    的组合语义，得自己剪枝，容易漏掉 `followlinks` 的坑
    （符号链接成环会让遍历永不结束）。这里用显式栈 + 已访问 inode 集合。
  - **排序必须确定**。文件系统返回顺序不保证，同一台机器两次结果都可能不同，
    所以所有输出都按相对路径排序。
"""

from __future__ import annotations

import os
from typing import Dict, Iterable, List, Optional, Set, Tuple

from ctxport.errors import SourceError
from ctxport.util import globre, paths

AGENTS_NAME = "AGENTS.md"
SKILL_NAME = "SKILL.md"
MCP_NAMES = ("mcp.json", "mcp.jsonc", "tools.json", "tools.jsonc")
GITIGNORE = ".gitignore"

# 显式文件清单（`ctxport --files` 直接给定）用这个分隔
LIST_SEP = ","


class FoundFile:
    __slots__ = ("rel", "abs", "size", "kind")

    def __init__(self, rel: str, abs_path: str, size: int, kind: str) -> None:
        self.rel = rel
        self.abs = abs_path
        self.size = size
        self.kind = kind

    def to_dict(self) -> Dict[str, object]:
        return {"path": self.rel, "size": self.size, "kind": self.kind}

    def __repr__(self) -> str:      # pragma: no cover
        return "<Found %s %s>" % (self.kind, self.rel)


class ScanResult:
    __slots__ = ("agents", "skills", "tools", "warnings", "scanned_dirs")

    def __init__(self) -> None:
        self.agents: List[FoundFile] = []
        self.skills: List[FoundFile] = []
        self.tools: List[FoundFile] = []
        self.warnings: List[str] = []
        self.scanned_dirs = 0

    @property
    def total(self) -> int:
        return len(self.agents) + len(self.skills) + len(self.tools)

    def to_dict(self) -> Dict[str, object]:
        return {
            "agents": [f.to_dict() for f in self.agents],
            "skills": [f.to_dict() for f in self.skills],
            "tools": [f.to_dict() for f in self.tools],
            "warnings": list(self.warnings),
            "scanned_dirs": self.scanned_dirs,
        }


def _read_gitignore(root: str) -> List[str]:
    p = os.path.join(root, GITIGNORE)
    if not os.path.isfile(p):
        return []
    out: List[str] = []
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            for line in f:
                s = line.strip()
                if not s or s.startswith("#"):
                    continue
                out.append(s)
    except OSError:
        return []
    return out


def _ignored(rel: str, name: str, dirs: Set[str], globs: List[str],
             git_patterns: List[str]) -> bool:
    if name in dirs:
        return True
    if globre.any_match(globs, rel):
        return True
    if globs and globre.any_match(globs, rel + "/"):
        return True
    if git_patterns:
        # gitignore 的目录规则常见写法 `build/`，去掉尾部斜杠再比
        for pat in git_patterns:
            p = pat.rstrip("/")
            if p.startswith("/"):
                if globre.matches(p[1:], rel) or rel.startswith(p[1:] + "/"):
                    return True
            elif pat.endswith("/"):
                if rel == p or rel.startswith(p + "/") or ("/" + p + "/") in ("/" + rel + "/"):
                    return True
            elif globre.matches(p, rel):
                return True
    return False


def scan(root: str, ignore_dirs: Iterable[str] = (),
         ignore_globs: Iterable[str] = (),
         respect_gitignore: bool = True,
         max_depth: int = 12,
         visited_limit: int = 20000) -> ScanResult:
    """遍历 root，收集 AGENTS.md / SKILL.md / mcp.json。"""
    res = ScanResult()
    dirs = set(ignore_dirs or ())
    globs = [str(g) for g in (ignore_globs or ())]
    git_patterns = _read_gitignore(root) if respect_gitignore else []

    root = os.path.abspath(root)
    # Windows 的 st_ino 在多数 NTFS 上是 0，同设备所有目录都会撞成 (dev,0)，
    # 于是「第一个目录之后全被判成环」。用 realpath 字符串当身份更可靠。
    stack: List[Tuple[str, int]] = [(root, 0)]
    seen_real: Set[str] = set()

    while stack:
        cur, depth = stack.pop()
        # 直接用相对 root 的 relpath 字符串，而不是 paths.relpath 算前缀：
        # Windows 上 tempfile 会给 8.3 短名（ADMINI~1），abspath 后两侧不一致，
        # 前缀比较会失败并把整段绝对路径当成相对路径抛出去。
        rel_dir = os.path.relpath(cur, root).replace("\\", "/")
        if rel_dir == ".":
            rel_dir = ""
        if depth > max_depth:
            res.warnings.append("超过最大深度 %d，跳过 %s" % (max_depth, rel_dir or "."))
            continue

        try:
            real = os.path.realpath(cur).lower()
            if real in seen_real:
                res.warnings.append("路径重复访问（符号链接成环？），跳过 %s"
                                    % (rel_dir or "."))
                continue
            seen_real.add(real)
        except OSError as exc:
            res.warnings.append("无法解析 %s: %s" % (rel_dir or ".", exc))
            continue

        try:
            entries = sorted(os.listdir(cur))
        except OSError as exc:
            res.warnings.append("无法读取目录 %s: %s" % (rel_dir or ".", exc))
            continue

        res.scanned_dirs += 1
        subdirs: List[Tuple[str, int]] = []

        for name in entries:
            full = os.path.join(cur, name)
            rel = paths.join(rel_dir, name) if rel_dir else name
            try:
                is_dir = os.path.isdir(full)
            except OSError:
                continue

            if is_dir:
                if _ignored(rel, name, dirs, globs, git_patterns):
                    continue
                subdirs.append((full, depth + 1))
                continue

            if name == AGENTS_NAME:
                res.agents.append(FoundFile(rel, full, _size(full), "agents"))
            elif name == SKILL_NAME:
                res.skills.append(FoundFile(rel, full, _size(full), "skill"))
            elif name in MCP_NAMES:
                res.tools.append(FoundFile(rel, full, _size(full), "tools"))

        # 反序压栈，保证弹出顺序与字典序一致
        for item in reversed(subdirs):
            stack.append(item)

        if res.total > visited_limit:
            res.warnings.append("文件数超过上限 %d，提前结束扫描" % visited_limit)
            break

    res.agents.sort(key=lambda f: f.rel)
    res.skills.sort(key=lambda f: f.rel)
    res.tools.sort(key=lambda f: f.rel)
    return res


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def expand_explicit(root: str, spec: str) -> List[str]:
    """把 `--files a.md,b.md` 或 `--files glob` 展开成相对路径清单。"""
    out: List[str] = []
    res = scan(root)
    all_files = [f.rel for f in res.agents + res.skills + res.tools]
    for raw in spec.split(LIST_SEP):
        item = raw.strip()
        if not item:
            continue
        if globre.looks_like_glob(item):
            hits = globre.expand_star(item, all_files)
            if not hits:
                raise SourceError("显式文件模式无匹配: %s" % item)
            out.extend(hits)
        else:
            norm = paths.normalize(item)
            if norm not in all_files:
                raise SourceError("显式文件不存在: %s" % item)
            out.append(norm)
    # 去重保序
    seen: Set[str] = set()
    uniq: List[str] = []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def group_by_dir(files: List[FoundFile]) -> Dict[str, List[FoundFile]]:
    buckets: Dict[str, List[FoundFile]] = {}
    for f in files:
        d = paths.normalize(paths.normalize(f.rel) + "/..")
        buckets.setdefault("" if d == "." else d, []).append(f)
    return buckets


def depth_of(rel_dir: str) -> int:
    d = paths.normalize(rel_dir)
    if d in (".", ""):
        return 0
    return d.count("/") + 1
