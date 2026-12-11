"""模板渲染：`{{var}}` / `{{var | default: x}}` / `{{#section}}...{{/section}}`。

**为什么不做完整的 Jinja**：
  1. 零依赖；
  2. 上下文注入场景里，模板来自仓库（可能被 PR 改），
     支持函数调用/属性访问 = 把仓库内容变成代码执行面；
  3. 我们只需要三种能力：变量、默认值、区块。

安全约束（写死在实现里）：
  - 只允许 `[A-Za-z_][A-Za-z0-9_.]*` 形式的变量名，其它一律原样保留并记 warning；
  - 渲染轮数上限 8，超过抛 MaxRoundsExceeded（防 a: "{{b}}" b: "{{a}}"）；
  - 没有 `eval` / `getattr` / 任何反射。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Set, Tuple

from ctxport.errors import MaxRoundsExceeded, TemplateError

MAX_ROUNDS = 8

_VAR_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*"
                     r"(?:\|\s*default\s*:\s*([^}]*))?\}\}")
_SECTION_RE = re.compile(r"\{\{\s*#([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}"
                         r"(.*?)"
                         r"\{\{\s*/\1\s*\}\}", re.DOTALL)
_INVERT_RE = re.compile(r"\{\{\s*\^([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}"
                        r"(.*?)"
                        r"\{\{\s*/\1\s*\}\}", re.DOTALL)


class RenderResult:
    __slots__ = ("text", "used", "unresolved")

    def __init__(self, text: str, used: Set[str], unresolved: List[str]) -> None:
        self.text = text
        self.used = used
        self.unresolved = unresolved

    @property
    def ok(self) -> bool:
        return not self.unresolved


def _lookup(ctx: Dict[str, Any], dotted: str) -> Tuple[bool, Any]:
    cur: Any = ctx
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return False, None
        cur = cur[part]
    return True, cur


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value) if isinstance(value, float) else str(value)
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return ", ".join(_stringify(v) for v in value)
    if isinstance(value, dict):
        return ", ".join("%s=%s" % (k, _stringify(v)) for k, v in sorted(value.items()))
    return str(value)


def render(template: str, ctx: Dict[str, Any],
           strict: bool = False) -> RenderResult:
    """渲染一次（不含递归解引用）。"""
    used: Set[str] = set()
    unresolved: List[str] = []

    def _sub_section(m: "re.Match") -> str:
        name = m.group(1)
        body = m.group(2)
        found, value = _lookup(ctx, name)
        if not found:
            unresolved.append(name)
            return ""
        used.add(name)
        return _render_body(body, value, ctx, used, unresolved)

    def _sub_invert(m: "re.Match") -> str:
        name = m.group(1)
        found, value = _lookup(ctx, name)
        if found and value not in (None, "", False, [], {}, 0):
            return ""
        used.add(name)
        return m.group(2)

    out = _INVERT_RE.sub(_sub_invert, template)
    out = _SECTION_RE.sub(_sub_section, out)

    def _sub_var(m: "re.Match") -> str:
        name = m.group(1)
        default = m.group(2)
        found, value = _lookup(ctx, name)
        if found and value not in (None, ""):
            used.add(name)
            return _stringify(value)
        if default is not None:
            used.add(name)
            d = default.strip()
            if len(d) >= 2 and d[0] == d[-1] and d[0] in "'\"":
                d = d[1:-1]
            return d
        if strict:
            unresolved.append(name)
        return ""

    return RenderResult(_VAR_RE.sub(_sub_var, out), used, unresolved)


def _render_body(body: str, value: Any, ctx: Dict[str, Any],
                 used: Set[str], unresolved: List[str]) -> str:
    """区块渲染：字典当子上下文，列表按项重复。"""
    if isinstance(value, dict):
        nested = dict(ctx)
        nested.update(value)
        return render(body, nested).text
    if isinstance(value, (list, tuple)):
        chunks = []
        for i, item in enumerate(value):
            nested = dict(ctx)
            if isinstance(item, dict):
                nested.update(item)
            nested["index"] = i
            nested["item"] = item
            chunks.append(render(body, nested).text)
        return "".join(chunks)
    if value is True:
        return render(body, ctx).text
    if value in (False, None, "", 0):
        return ""
    return render(body, ctx).text


def render_deep(template: str, ctx: Dict[str, Any],
                strict: bool = False) -> RenderResult:
    """多轮渲染，直到不再变化或达到上限。

    为什么要多轮：上下文模板里常见「片段 A 由变量 B 组成，而 B 本身也是
    模板」。一次性渲染只能解一层，剩下的 `{{...}}` 会原样进入 prompt，
    模型读到的就是字面的花括号。
    """
    used: Set[str] = set()
    text = template
    for _round in range(MAX_ROUNDS):
        res = render(text, ctx, strict=strict)
        used |= res.used
        if res.text == text:
            return RenderResult(text, used, res.unresolved)
        text = res.text
    if "{{" in text:
        raise MaxRoundsExceeded(
            "渲染 %d 轮后仍残留变量，疑似变量互相引用" % MAX_ROUNDS,
            residual=text[:120])
    return RenderResult(text, used, [])


def referenced_vars(template: str) -> List[str]:
    """静态提取模板引用的变量名（去重、排序）。

    用途：编译期就能发现「模板要用到 skills 列表，但配置里没定义」，
    不用等到运行时。
    """
    names: Set[str] = set()
    for m in _VAR_RE.finditer(template):
        names.add(m.group(1))
    for m in _SECTION_RE.finditer(template):
        names.add(m.group(1))
    for m in _INVERT_RE.finditer(template):
        names.add(m.group(1))
    return sorted(names)


def validate_template(template: str) -> List[str]:
    """检查未闭合的区块与非法变量名，返回问题清单（空表示 OK）。

    不能用「收集全部 #name 与 /name 再比对」的做法：
    嵌套区块 `{{#a}}{{{#b}}...{{/b}}{{/a}}` 展开后顺序是 a,b,b,a，
    简单排序比对会得出错误的通过结论。这里用栈做真正的配对。

    另外支持 ``{{!注释}}``：注释里的花括号不参与变量检查。

    注意：区块体内的 `{{key}}` 是**迭代变量**（渲染时由当前元素提供），
    静态检查无法知道它有没有被赋值，所以区块体内的变量一律不做
    「未知变量」判定——否则每个用到 `{{#list}}...{{item.field}}...{{/list}}`
    的模板都会被误报。
    """
    problems: List[str] = []
    cleaned = re.sub(r"\{\{!.*?\}\}", "", template, flags=re.DOTALL)

    # 先把所有区块（含嵌套）整段抹掉，剩下的才是「顶层变量」
    top_level = cleaned
    prev = None
    guard = 0
    while prev != top_level and guard < 32:
        prev = top_level
        top_level = _SECTION_RE.sub("", top_level)
        top_level = _INVERT_RE.sub("", top_level)
        guard += 1

    stack: List[str] = []
    token_re = re.compile(r"\{\{\s*([#/^]?)\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}")
    for m in token_re.finditer(cleaned):
        kind, name = m.group(1), m.group(2)
        if kind in ("#", "^"):
            stack.append(name)
        elif kind == "/":
            if not stack:
                problems.append("多余的闭合标签 {{/%s}}" % name)
            elif stack[-1] != name:
                problems.append("闭合标签不匹配：期望 {{/%s}} 实际 {{/%s}}"
                                % (stack[-1], name))
                stack.pop()
            else:
                stack.pop()
    for left in stack:
        problems.append("区块未闭合: {{#%s}}" % left)

    for m in re.finditer(r"\{\{(.*?)\}\}", top_level, re.DOTALL):
        inner = m.group(1).strip()
        if inner.startswith(("#", "/", "^")):
            continue
        if not _VAR_RE.fullmatch(m.group(0)):
            problems.append("无法识别的模板表达式: {{%s}}" % inner[:40])
    return problems


def top_level_vars(template: str) -> List[str]:
    """只取顶层变量（区块外），用于「未知变量」检查。"""
    cleaned = re.sub(r"\{\{!.*?\}\}", "", template, flags=re.DOTALL)
    prev = None
    guard = 0
    while prev != cleaned and guard < 32:
        prev = cleaned
        cleaned = _SECTION_RE.sub("", cleaned)
        cleaned = _INVERT_RE.sub("", cleaned)
        guard += 1
    names: Set[str] = set()
    for m in _VAR_RE.finditer(cleaned):
        names.add(m.group(1))
    return sorted(names)
