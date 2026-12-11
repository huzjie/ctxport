"""AGENTS.md front-matter 切分。

格式约束（刻意做成和 Jekyll / Hugo 一致，降低迁移成本）：
    ---            <- 必须是文件第一行的三个短横线（BOM 之外不能有空白）
    key: value
    ---
    正文...

三个必须做对的点，每一个做错都会静默产出错误内容：
  1. **只认第一行**。正文里出现 `---`（Markdown 分隔线）极常见，
     用 `text.count('---') >= 2` 之类判断会把正文腰斩。
  2. **BOM**。Windows 编辑器保存的 UTF-8 带 BOM，`text[0] == '-'` 直接为假，
     于是整篇 front-matter 被当正文塞进上下文，白烧几千 token。
  3. **CRLF**。不能只按 `\\n` 切，否则首行的 `---\\r` 匹配不上。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple

from ctxport.errors import FrontmatterError

_FENCE = "---"


class Document:
    """一篇带 front-matter 的 Markdown。"""

    __slots__ = ("meta", "body", "raw", "had_frontmatter", "line_offset")

    def __init__(self, meta: Dict[str, Any], body: str, raw: str,
                 had_frontmatter: bool, line_offset: int) -> None:
        self.meta = meta
        self.body = body
        self.raw = raw
        self.had_frontmatter = had_frontmatter
        self.line_offset = line_offset

    def __repr__(self) -> str:  # pragma: no cover
        return "<Document fm=%s body=%d chars>" % (
            self.had_frontmatter, len(self.body))


def split(text: str) -> Document:
    """切分 front-matter。没有 front-matter 时 meta 为 {} 且 body == text。"""
    from ctxport.util import yamlite

    if text.startswith("\ufeff"):
        text = text[1:]

    # 统一成 \n，但记录原本是否有 CRLF（错误信息里要指对行）
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")

    if not lines or lines[0].strip() != _FENCE:
        return Document({}, normalized, normalized, False, 0)

    end = -1
    for i in range(1, len(lines)):
        if lines[i].strip() == _FENCE:
            end = i
            break
    if end < 0:
        raise FrontmatterError(
            "第 1 行以 `---` 开头但找不到结束的 `---`。"
            "如果你只是想在文首画分隔线，请改成 `***`")

    fm_text = "\n".join(lines[1:end])
    body = "\n".join(lines[end + 1:])
    try:
        meta = yamlite.parse(fm_text)
    except FrontmatterError:
        raise
    except Exception as exc:                      # noqa: BLE001
        raise FrontmatterError(
            "front-matter 解析失败: %s" % exc, line_offset=1) from None

    if meta is None:
        meta = {}
    if not isinstance(meta, dict):
        raise FrontmatterError("front-matter 必须是 key: value 结构，实际是 %s"
                               % type(meta).__name__)
    return Document(_normalize_keys(meta), body, normalized, True, end + 1)


def _normalize_keys(meta: Dict[str, Any]) -> Dict[str, Any]:
    """把 `always-apply` 这类连字符键统一成下划线，读起来只在代码里用一种。"""
    out: Dict[str, Any] = {}
    for k, v in meta.items():
        key = str(k).strip().lower().replace("-", "_")
        out[key] = v
    return out


def coerce_list(value: Any) -> list:
    """front-matter 里的列表字段有四种写法，统一成 list。

    pattern: a.md
    pattern: [a.md, b.md]
    pattern:
      - a.md
    pattern: "a.md, b.md"      <- 逗号分隔的裸串，作者最容易这么写
    """
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return []
        if "," in s:
            return [p.strip() for p in s.split(",") if p.strip()]
        return [s]
    return [str(value)]


def coerce_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    if s in ("true", "yes", "on", "1"):
        return True
    if s in ("false", "no", "off", "0"):
        return False
    return default


def coerce_int(value: Any, default: int = 0) -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(str(value).strip())
    except ValueError:
        return default


_GLOB_CHARS = re.compile(r"[*?\[]")


def looks_like_glob(pattern: str) -> bool:
    return bool(_GLOB_CHARS.search(pattern))
