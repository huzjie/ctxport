"""文件引用层：显式把若干文件内容塞进上下文。

三个必须做对的点：

1. **二进制检测**。把一张 PNG 当文本读进来，模型看到的是乱码，
   而且 token 数会翻好几倍（替换字符一个算一个）。
2. **按行截断而不是按字节**。按字节截断会把 UTF-8 多字节字符劈开，
   输出里出现 `\\ufffd`。
3. **截断要显式标记**。不标记的话，模型会把「只看到前 200 行」
   当成「文件就这么长」，然后自信地断言「这个文件没有 X」。
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from ctxport.errors import SourceError
from ctxport.util import paths

_BINARY_SNIFF = 8192
_TEXT_HINTS = (".md", ".txt", ".py", ".js", ".ts", ".tsx", ".jsx", ".json",
               ".yaml", ".yml", ".toml", ".ini", ".cfg", ".sh", ".go",
               ".rs", ".java", ".kt", ".rb", ".php", ".sql", ".html",
               ".css", ".scss", ".xml", ".csv", ".tsv", ".c", ".h",
               ".cpp", ".hpp", ".cs", ".swift", ".lua", ".ex", ".exs",
               ".vue", ".svelte", ".proto", ".graphql", ".env", ".conf")

LANG_MAP = {
    ".py": "python", ".js": "javascript", ".ts": "typescript",
    ".tsx": "tsx", ".jsx": "jsx", ".go": "go", ".rs": "rust",
    ".java": "java", ".kt": "kotlin", ".rb": "ruby", ".php": "php",
    ".sh": "bash", ".sql": "sql", ".json": "json", ".yaml": "yaml",
    ".yml": "yaml", ".toml": "toml", ".html": "html", ".css": "css",
    ".xml": "xml", ".md": "markdown", ".csv": "csv", ".c": "c",
    ".h": "c", ".cpp": "cpp", ".cs": "csharp", ".swift": "swift",
    ".vue": "vue", ".proto": "protobuf", ".graphql": "graphql",
}


def is_binary(head: bytes) -> bool:
    """NUL 字节出现基本就是二进制；再补一条 UTF-8 解码失败率。"""
    if b"\x00" in head:
        return True
    if not head:
        return False
    try:
        head.decode("utf-8")
        return False
    except UnicodeDecodeError:
        # 只在边界处断掉的情况很常见（正好切在多字节字符中间），
        # 用「替换字符比例」判更稳
        decoded = head.decode("utf-8", "replace")
        bad = decoded.count("\ufffd")
        return bad > max(1, len(decoded) // 50)


def load(root: str, rel: str, max_bytes: int = 262144,
         max_lines: int = 0) -> Dict[str, Any]:
    """读取一个文件，返回渲染所需的结构。"""
    full = paths.safe_resolve(root, rel)
    if full is None:
        raise SourceError("文件路径越界或非法: %s" % rel, path=rel)
    if not os.path.isfile(full):
        raise SourceError("文件不存在: %s" % rel, path=rel)

    size = os.path.getsize(full)
    with open(full, "rb") as f:
        head = f.read(min(size, _BINARY_SNIFF))

    if is_binary(head):
        return {"path": paths.normalize(rel), "content": "",
                "lang": "", "truncated": False, "binary": True,
                "size": size, "note": "二进制文件，已跳过"}

    read_bytes = min(size, max(max_bytes, 1))
    with open(full, "rb") as f:
        raw = f.read(read_bytes)
    text = raw.decode("utf-8", "replace")

    truncated = False
    if size > read_bytes:
        truncated = True
        # 尽量停在行边界，避免半个字符
        cut = text.rfind("\n")
        if cut > 0:
            text = text[:cut + 1]

    if max_lines > 0:
        lines = text.split("\n")
        if len(lines) > max_lines:
            text = "\n".join(lines[:max_lines]) + "\n"
            truncated = True

    ext = paths.split_ext(rel)[1]
    return {
        "path": paths.normalize(rel),
        "content": text,
        "lang": LANG_MAP.get(ext, ""),
        "truncated": truncated,
        "binary": False,
        "size": size,
        "note": "",
    }


def is_text_name(rel: str) -> bool:
    ext = paths.split_ext(rel)[1]
    return ext in _TEXT_HINTS


def summarize(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "count": len(items),
        "skipped_binary": sum(1 for i in items if i.get("binary")),
        "truncated": sum(1 for i in items if i.get("truncated")),
        "bytes": sum(int(i.get("size") or 0) for i in items),
    }


def render_inline(item: Dict[str, Any], base_path: str = "") -> str:
    path = item.get("path", "")
    if item.get("binary"):
        return "#### %s%s  \n<二进制文件，已跳过>\n" % (base_path, path)
    note = "（已截断）" if item.get("truncated") else ""
    lang = item.get("lang", "")
    return "#### %s%s%s\n```%s\n%s\n```\n" % (
        base_path, path, note, lang, (item.get("content") or "").rstrip())
