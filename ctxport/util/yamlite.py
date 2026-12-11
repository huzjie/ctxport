"""YAML 子集解析器。

为什么手写：零依赖是本项目的硬约束。真实 YAML 规范太大，
但 AGENTS.md / SKILL.md 的 front-matter 实际只用到块 map、块序列、
行内流式 `[a, b]` / `{k: v}`、以及多行字面量 `|` / `>`。

支持的子集（明确写死在这里，超出范围就报错而不是猜）：
  - 注释 `#`（不在引号内）
  - 两级以上缩进嵌套 map
  - `- item` 序列（含 `- key: v` 的 map 序列）
  - 引号字符串（单/双，双引号支持 \\n \\t \\" \\\\ 转义）
  - 布尔/整数/浮点/null 裸值
  - 块标量 `|`（保留换行）与 `>`（折叠成空格）
  - 行内 `[1, 2, "x"]` 与 `{a: 1, b: 2}`

不支持（会抛 SpecParseError 而不是静默降级）：
  锚点 `&x` / 引用 `*x`、多文档 `---`、tab 缩进、复杂键 `? key`。

这条「不支持就报错」的规则是从实战里来的：
静默把 `<<: *base` 当成普通 key，会让合并的值整段丢失，
而输出看起来仍然「正常」。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ctxport.errors import SpecParseError


def parse(text: str) -> Any:
    """解析全文，返回 dict / list / 标量。"""
    if "\n---" in text.replace("\r\n", "\n"):
        raise SpecParseError("多文档 YAML（---）不支持")
    lines = _split_lines(text)
    if not lines:
        return None
    return _Parser(lines).parse_block(lines[0].indent, 0)


def parse_fragment(text: str) -> Any:
    """解析一段可能只是标量/流式的片段（用于行内值）。"""
    s = text.strip()
    if not s:
        return None
    if s[0] in "[{":
        val, pos = _parse_flow(s, 0)
        if s[pos:].strip():
            raise SpecParseError("流式结构后有多余字符: %r" % s[pos:])
        return val
    return _parse_scalar(s)


# ---------------------------------------------------------------------------
# 行拆分
# ---------------------------------------------------------------------------

class _Line:
    __slots__ = ("indent", "text", "no")

    def __init__(self, indent: int, text: str, no: int) -> None:
        self.indent = indent
        self.text = text
        self.no = no

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return "<L%d i=%d %r>" % (self.no, self.indent, self.text)


def _split_lines(text: str) -> List[_Line]:
    out: List[_Line] = []
    for no, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise SpecParseError("第 %d 行用了 tab 缩进，YAML 不允许" % no)
        stripped = _strip_comment(raw)
        if not stripped.strip():
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        out.append(_Line(indent, stripped.strip(), no))
    return out


def _strip_comment(line: str) -> str:
    """去掉行尾注释，但尊重引号。"""
    in_s = in_d = False
    prev = ""
    for i, ch in enumerate(line):
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s:
            # 双引号内的 \" 不算结束
            if prev != "\\":
                in_d = not in_d
        elif ch == "#" and not in_s and not in_d:
            if i == 0 or line[i - 1] in " \t":
                return line[:i].rstrip()
        prev = ch
    return line.rstrip()


# ---------------------------------------------------------------------------
# 块解析
# ---------------------------------------------------------------------------

class _Parser:
    def __init__(self, lines: List[_Line]) -> None:
        self.lines = lines
        self.i = 0

    # -- 入口 --------------------------------------------------------------

    def parse_block(self, min_indent: int, depth: int) -> Any:
        if depth > 32:
            raise SpecParseError("嵌套超过 32 层，疑似结构错误")
        if self.i >= len(self.lines):
            return None
        line = self.lines[self.i]
        if line.text.startswith("- "):
            return self._parse_seq(line.indent, depth)
        if line.text == "-":
            return self._parse_seq(line.indent, depth)
        return self._parse_map(line.indent, depth)

    # -- 序列 --------------------------------------------------------------

    def _parse_seq(self, indent: int, depth: int) -> List[Any]:
        out: List[Any] = []
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if line.indent != indent or not (
                    line.text.startswith("- ") or line.text == "-"):
                break
            body = line.text[1:].strip()
            self.i += 1

            if not body:
                # `-` 后面换行，子块在更深缩进里
                nxt = self._peek()
                if nxt is not None and nxt.indent > indent:
                    out.append(self.parse_block(nxt.indent, depth + 1))
                else:
                    out.append(None)
                continue

            if _looks_like_mapping(body):
                # `- key: v` 起头的 map 序列项：把它当成一个缩进多 2 的 map，
                # 同时把后续同层级的续行（缩进 == indent + 2）接进来。
                out.append(self._parse_seq_map_item(body, indent, depth))
                continue

            if body[0] in "[{":
                val, pos = _parse_flow(body, 0)
                if body[pos:].strip():
                    raise SpecParseError("流式结构后有残留: %r" % body[pos:])
                out.append(val)
                continue

            out.append(_parse_scalar(body))
        return out

    def _parse_seq_map_item(self, first: str, indent: int, depth: int) -> Dict[str, Any]:
        """`- key: v` 这一行的续行处理。

        难点在于续行的缩进是相对 `-` 而不是相对 key 的：
            - name: a
              args: 2      <- 缩进 2，与 `- ` 之后的列对齐
        """
        item: Dict[str, Any] = {}
        self._consume_kv(first, item, indent + 2, depth)

        while self.i < len(self.lines):
            line = self.lines[self.i]
            if line.indent <= indent:
                break
            if line.text.startswith("- ") and line.indent == indent + 2:
                # 少见但合法：`- - a` 形式，退化处理
                break
            if _looks_like_mapping(line.text):
                self.i += 1
                self._consume_kv(line.text, item, line.indent, depth,
                                 owner_indent=indent + 2)
            else:
                break
        return item

    # -- map ---------------------------------------------------------------

    def _parse_map(self, indent: int, depth: int) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if line.indent != indent:
                if line.indent < indent:
                    break
                # 缩进比预期深，说明上一行没开子块就出现了孤儿行
                raise SpecParseError(
                    "第 %d 行缩进 %d 不在预期层级 %d" % (line.no, line.indent, indent))
            if line.text.startswith("- ") or line.text == "-":
                break
            self.i += 1
            self._consume_kv(line.text, out, indent, depth, owner_indent=indent)
        return out

    def _consume_kv(self, text: str, out: Dict[str, Any], indent: int,
                    depth: int, owner_indent: Optional[int] = None) -> None:
        key, rest = _split_key(text)
        if key in out and not out[key] is None and out[key] != []:
            raise SpecParseError("重复的键 %r" % key)

        if rest == "":
            nxt = self._peek()
            if nxt is not None and nxt.indent > indent:
                out[key] = self.parse_block(nxt.indent, depth + 1)
            elif nxt is not None and nxt.indent == indent and owner_indent is not None \
                    and owner_indent != indent and nxt.text.startswith("- "):
                out[key] = self._parse_seq(nxt.indent, depth + 1)
            else:
                out[key] = None
            return

        if rest in ("|", "|-", "|+", ">", ">-", ">+"):
            out[key] = self._parse_block_scalar(rest, indent)
            return

        if rest[0] in "[{":
            val, pos = _parse_flow(rest, 0)
            if rest[pos:].strip():
                raise SpecParseError("流式结构后有残留: %r" % rest[pos:])
            out[key] = val
            return

        out[key] = _parse_scalar(rest)

    def _parse_block_scalar(self, header: str, indent: int) -> str:
        style = header[0]
        chomp = header[1:] if len(header) > 1 else ""
        collected: List[str] = []
        base: Optional[int] = None
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if line.indent <= indent:
                break
            if base is None:
                base = line.indent
            collected.append(line.text)
            self.i += 1
        if style == "|":
            body = "\n".join(collected)
        else:
            body = " ".join(collected)
        if chomp == "-":
            return body
        if chomp == "+":
            return body + "\n"
        return body + ("\n" if body else "")

    def _peek(self) -> Optional[_Line]:
        return self.lines[self.i] if self.i < len(self.lines) else None


def _looks_like_mapping(text: str) -> bool:
    if text.startswith(("[", "{")):
        return False
    in_s = in_d = False
    for ch in text:
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s:
            in_d = not in_d
        elif ch == ":" and not in_s and not in_d:
            return True
        elif ch in " \t" and not in_s and not in_d:
            # 键里出现空格但还没有冒号 -> 不是 map（保守处理）
            continue
    return False


_RESERVED = ("&", "*", "<<", "?", "!!")


def _reject_anchor(value: str) -> str:
    """值以 `&` / `*` 开头就是锚点定义或引用，必须报错。

    静默把 `a: &base 1` 解析成字符串 "&base 1" 是最坏的降级——
    配置看起来加载成功了，但值完全不是作者想要的。
    """
    v = value.lstrip()
    if v.startswith("&"):
        raise SpecParseError("YAML 锚点定义不支持: %r" % value)
    if v.startswith("*"):
        raise SpecParseError("YAML 锚点引用不支持: %r" % value)
    return value


def _split_key(text: str) -> Tuple[str, str]:
    in_s = in_d = False
    for i, ch in enumerate(text):
        if ch == "'" and not in_d:
            in_s = not in_s
        elif ch == '"' and not in_s:
            in_d = not in_d
        elif ch == ":" and not in_s and not in_d:
            key = text[:i].strip()
            rest = text[i + 1:].strip()
            if key.startswith("?"):
                raise SpecParseError("复杂键 `? key` 不支持: %r" % key)
            if key in ("<<",) or key.startswith("*"):
                raise SpecParseError("YAML 合并/锚点不支持: %r" % key)
            if key.startswith("&"):
                raise SpecParseError("YAML 锚点不支持: %r" % key)
            return _unquote(key), _reject_anchor(rest)
    raise SpecParseError("无法识别的行（缺少 `:`）: %r" % text)


# ---------------------------------------------------------------------------
# 标量 / 流式
# ---------------------------------------------------------------------------

_ESCAPES = {
    "n": "\n", "t": "\t", "r": "\r", "0": "\0",
    '"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f",
}


def _unquote(s: str) -> str:
    if len(s) >= 2 and s[0] == s[-1] == "'":
        return s[1:-1].replace("''", "'")
    if len(s) >= 2 and s[0] == s[-1] == '"':
        out: List[str] = []
        i = 1
        while i < len(s) - 1:
            ch = s[i]
            if ch == "\\" and i + 1 < len(s) - 1:
                nxt = s[i + 1]
                out.append(_ESCAPES.get(nxt, "\\" + nxt))
                i += 2
                continue
            out.append(ch)
            i += 1
        return "".join(out)
    return s


def _parse_scalar(raw: str) -> Any:
    s = raw.strip()
    if not s:
        return None
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        return _unquote(s)
    low = s.lower()
    if low in ("null", "~"):
        return None
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if s in (".inf", "+.inf"):
        return float("inf")
    if s == "-.inf":
        return float("-inf")
    if s == ".nan":
        return float("nan")
    try:
        return int(s, 10)
    except ValueError:
        pass
    try:
        if s.lstrip("+-").replace(".", "", 1).replace("_", "").isdigit():
            return float(s.replace("_", ""))
    except ValueError:
        pass
    return s


def _parse_flow(s: str, pos: int) -> Tuple[Any, int]:
    """解析行内流式结构，返回 (值, 结束位置)。"""
    while pos < len(s) and s[pos] in " \t":
        pos += 1
    if pos >= len(s):
        raise SpecParseError("流式结构提前结束")

    if s[pos] == "[":
        return _parse_flow_seq(s, pos + 1)
    if s[pos] == "{":
        return _parse_flow_map(s, pos + 1)
    raise SpecParseError("流式结构应以 [ 或 { 开头: %r" % s[pos:])


def _parse_flow_seq(s: str, pos: int) -> Tuple[List[Any], int]:
    out: List[Any] = []
    while True:
        while pos < len(s) and s[pos] in " \t,":
            if s[pos] == ",":
                pos += 1
                continue
            pos += 1
        if pos >= len(s):
            raise SpecParseError("流式序列缺少 `]`")
        if s[pos] == "]":
            return out, pos + 1
        val, pos = _parse_flow_value(s, pos)
        out.append(val)


def _parse_flow_map(s: str, pos: int) -> Tuple[Dict[str, Any], int]:
    out: Dict[str, Any] = {}
    while True:
        while pos < len(s) and s[pos] in " \t,":
            if s[pos] == ",":
                pos += 1
                continue
            pos += 1
        if pos >= len(s):
            raise SpecParseError("流式 map 缺少 `}`")
        if s[pos] == "}":
            return out, pos + 1
        key, pos = _parse_flow_value(s, pos, stop_at_colon=True)
        while pos < len(s) and s[pos] in " \t":
            pos += 1
        if pos >= len(s) or s[pos] != ":":
            raise SpecParseError("流式 map 中键后缺少 `:`")
        val, pos = _parse_flow_value(s, pos + 1)
        out[str(key)] = val


def _parse_flow_value(s: str, pos: int, stop_at_colon: bool = False) -> Tuple[Any, int]:
    while pos < len(s) and s[pos] in " \t":
        pos += 1
    if pos >= len(s):
        raise SpecParseError("流式值缺失")
    ch = s[pos]
    if ch in "[{":
        return _parse_flow(s, pos)
    if ch in "'\"":
        quote = ch
        i = pos + 1
        buf: List[str] = []
        while i < len(s):
            if s[i] == "\\" and quote == '"' and i + 1 < len(s):
                buf.append(_ESCAPES.get(s[i + 1], s[i + 1]))
                i += 2
                continue
            if s[i] == quote:
                break
            buf.append(s[i])
            i += 1
        else:
            raise SpecParseError("引号未闭合: %r" % s[pos:])
        return _parse_scalar(quote + "".join(buf) + quote), i + 1

    stops = ",]}" + (":" if stop_at_colon else "")
    i = pos
    while i < len(s) and s[i] not in stops:
        i += 1
    return _parse_scalar(s[pos:i]), i
