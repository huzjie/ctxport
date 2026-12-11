# -*- coding: utf-8 -*-
"""引用解析：`@pack:skill#fragment` 这类引用的词法分析。

为什么自己写一个小解析器而不用正则：

引用语法看着简单，但边界情况全是坑：
  - 片段 id 里可能有中文、`-`、`.`，也可能被引号括起来含空格
  - `@@` 是转义（字面量 `@`），不能当引用
  - 行内代码 `` `@pack:x` `` 里的引用不生效（那是示例）
  - 代码块里的引用不生效（同上）

正则写这些会变成一只不可读的怪物，且报错信息无法定位到列。
状态机 30 行就能写清，还能给出精确到字符的位置。
"""

from __future__ import annotations

import re
from typing import List, NamedTuple, Optional

REF_PREFIX = "@pack:"
MAX_REF_LEN = 200

# 引用名的终止字符。
#
# 中文标点必须在这里 —— 这是最容易被忽略、影响最大的一类问题：
# `见 @pack:checklist。` 在中文文档里极其常见，如果 `。` 不算终止符，
# 包名就会被解析成 `checklist。`（带句号），于是永远找不到目标包，
# 且报错信息看起来「包名明明是对的」。英文句号 `.` 反而**不能**进来，
# 因为包名里允许出现 `v1.2` 这种版本号。
_ID_STOP = set(" \t\r\n`'\"),;]}<>"
               "。，、；：？！（）【】《》「」『』…—""''")


class Ref(NamedTuple):
    """一个引用。"""

    line: int          # 1-based 行号
    col: int           # 1-based 列号
    pack: str          # 包名
    fragment: str      # 片段 id（空 = 整包入口）
    raw: str           # 原始文本

    @property
    def target(self) -> str:
        return "%s#%s" % (self.pack, self.fragment) if self.fragment \
            else self.pack

    def to_dict(self) -> dict:
        return {"line": self.line, "col": self.col, "pack": self.pack,
                "fragment": self.fragment, "raw": self.raw}


class RefError(ValueError):
    pass


_FENCE = re.compile(r"^\s{0,3}(```|~~~)")


def _in_inline_code(line: str, pos: int) -> bool:
    """pos 是否落在行内反引号区间内。"""
    count = 0
    for i, ch in enumerate(line):
        if i >= pos:
            break
        if ch == "`":
            count += 1
    return count % 2 == 1


def parse_body(text: str, *, skip_code: bool = True) -> List[Ref]:
    """扫描一段文本，返回全部引用。"""
    refs: List[Ref] = []
    in_fence = False
    fence_mark = ""

    for lineno, line in enumerate((text or "").splitlines(), start=1):
        fm = _FENCE.match(line)
        if fm:
            mark = fm.group(1)
            if not in_fence:
                in_fence, fence_mark = True, mark
            elif mark == fence_mark:
                in_fence, fence_mark = False, ""
            continue
        if in_fence and skip_code:
            continue

        i = 0
        n = len(line)
        while i < n:
            ch = line[i]
            if ch != "@":
                i += 1
                continue
            # @@ 是转义，跳过两个
            if i + 1 < n and line[i + 1] == "@":
                i += 2
                continue
            if not line.startswith(REF_PREFIX, i):
                i += 1
                continue
            if skip_code and _in_inline_code(line, i):
                i += 1
                continue

            start = i
            i += len(REF_PREFIX)

            # 包名：可以是 `<name>` 或引号形式（含空格）或裸标识符
            if i < n and line[i] == "<":
                close = line.find(">", i + 1)
                if close < 0:
                    raise RefError("第 %d 行第 %d 列：`<` 未闭合" % (lineno, i + 1))
                pack = line[i + 1:close].strip()
                i = close + 1
            elif i < n and line[i] in "\"'":
                q = line[i]
                close = line.find(q, i + 1)
                if close < 0:
                    raise RefError("第 %d 行第 %d 列：引号未闭合" % (lineno, i + 1))
                pack = line[i + 1:close].strip()
                i = close + 1
            else:
                j = i
                while j < n and line[j] not in _ID_STOP and line[j] != "#":
                    j += 1
                pack = line[i:j].strip()
                i = j

            fragment = ""
            if i < n and line[i] == "#":
                i += 1
                if i < n and line[i] in "\"'":
                    q = line[i]
                    close = line.find(q, i + 1)
                    if close < 0:
                        raise RefError("第 %d 行第 %d 列：引号未闭合"
                                       % (lineno, i + 1))
                    fragment = line[i + 1:close].strip()
                    i = close + 1
                elif i < n and line[i] == "<":
                    close = line.find(">", i + 1)
                    if close < 0:
                        raise RefError("第 %d 行第 %d 列：`<` 未闭合"
                                       % (lineno, i + 1))
                    fragment = line[i + 1:close].strip()
                    i = close + 1
                else:
                    j = i
                    while j < n and line[j] not in _ID_STOP:
                        j += 1
                    fragment = line[i:j].strip()
                    i = j

            raw = line[start:i]
            if len(raw) > MAX_REF_LEN:
                raise RefError("第 %d 行：引用过长（%d 字符）" % (lineno, len(raw)))
            if not pack:
                raise RefError("第 %d 行第 %d 列：引用缺少包名" % (lineno, start + 1))
            refs.append(Ref(lineno, start + 1, pack, fragment, raw))

    return refs


def rewrite(text: str, mapping: dict, *, skip_code: bool = True) -> str:
    """按 {原始引用: 替换文本} 改写正文。"""
    if not mapping:
        return text
    out_lines: List[str] = []
    in_fence = False
    fence_mark = ""
    for line in (text or "").splitlines():
        fm = _FENCE.match(line)
        if fm:
            mark = fm.group(1)
            if not in_fence:
                in_fence, fence_mark = True, mark
            elif mark == fence_mark:
                in_fence, fence_mark = False, ""
            out_lines.append(line)
            continue
        if in_fence and skip_code:
            out_lines.append(line)
            continue
        cur = line
        for raw, rep in sorted(mapping.items(), key=lambda kv: -len(kv[0])):
            if raw in cur:
                cur = cur.replace(raw, rep)
        out_lines.append(cur)
    return "\n".join(out_lines)


def unresolved(refs: List[Ref], known_packs: Optional[set] = None,
               known_frags: Optional[dict] = None) -> List[Ref]:
    """挑出无法解析的引用。"""
    out: List[Ref] = []
    for r in refs:
        if known_packs is not None and r.pack not in known_packs:
            out.append(r)
            continue
        if r.fragment and known_frags is not None:
            frags = known_frags.get(r.pack)
            if frags is not None and r.fragment not in frags:
                out.append(r)
    return out
