"""预算层：把「装什么」变成「装多少」。

这是整个项目里最容易做错的一块，先把三个错误做法列出来：

  ❌ 先拼全量再按字符截断
     截到句子中间，模型读到半句话。更糟的是截断点落在 fenced code 里，
     整段输出变成未闭合代码块。

  ❌ 按固定比例无脑砍
     「每个 skill 砍 30%」在小 skill 上砍掉关键一句，在大 skill 上留了一堆废话。

  ❌ 超预算就报错
     真实场景里 90% 的超预算都能靠「先砍弹性、再砍可选」解决。

这里采用四级水位（从轻到重），每级都记录「砍了谁、砍了多少」：

    L0 full      完整正文
    L1 trim      去掉正文里的「示例 / 历史 / 附录」段，保留步骤
    L2 outline   只保留标题与首段（结构还在，细节没了）
    L3 head      只剩 front-matter 的 description（等于索引）

`shrink-flex`  只对弹性项（非 always、非依赖根）降级
`shrink-all`   允许对全部项降级，但不会低于 min_shrink_lines（除非它是 optional）
`fail`         不动内容，直接抛 BudgetOverflow
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from ctxport.errors import BudgetImpossible, BudgetOverflow
from ctxport.util import tokencount

LEVELS = ("full", "trim", "outline", "head")

# 判定「弹性」的方式：这几类内容最先被砍，因为它们对「怎么做」贡献最小
FLEX_HEADINGS = (
    "示例", "例子", "example", "examples", "历史", "changelog", "变更记录",
    "附录", "appendix", "参考", "references", "faq", "常见问题",
    "背景", "background", "延伸阅读", "TODO", "待办",
)
KEEP_HEADINGS = (
    "步骤", "流程", "step", "steps", "做法", "用法", "usage",
    "注意", "坑", "pitfall", "规则", "rule", "验收",
)


class Section:
    __slots__ = ("level", "title", "lines")

    def __init__(self, level: int, title: str, lines: List[str]) -> None:
        self.level = level
        self.title = title
        self.lines = lines

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def kind(self) -> str:
        t = self.title.lower()
        if any(h.lower() in t for h in FLEX_HEADINGS):
            return "flex"
        if any(h.lower() in t for h in KEEP_HEADINGS):
            return "core"
        return "neutral"

    def __repr__(self) -> str:      # pragma: no cover
        return "<Section h%d %r %d lines>" % (self.level, self.title,
                                              len(self.lines))


class BudgetItem:
    """一个待分配的上下文单元。"""

    __slots__ = ("key", "kind", "text", "priority", "optional", "level",
                 "cost", "original_cost", "stats")

    def __init__(self, key: str, kind: str, text: str, priority: int = 100,
                 optional: bool = False) -> None:
        self.key = key
        self.kind = kind            # agents | skills | tools | files
        self.text = text
        self.priority = priority
        self.optional = optional
        self.level = "full"
        self.cost = tokencount.estimate(text)
        self.original_cost = self.cost
        self.stats: Dict[str, Any] = {}

    def apply(self, level: str, new_text: str) -> None:
        self.level = level
        self.text = new_text
        self.cost = tokencount.estimate(new_text)

    @property
    def saved(self) -> int:
        return self.original_cost - self.cost

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "kind": self.kind,
            "level": self.level,
            "priority": self.priority,
            "optional": self.optional,
            "cost": self.cost,
            "original_cost": self.original_cost,
            "lines": tokencount.lines_of(self.text),
            "stats": dict(self.stats),
        }


# ---------------------------------------------------------------------------
# 分级压缩
# ---------------------------------------------------------------------------

def split_sections(body: str) -> List[Section]:
    """按 Markdown 标题切段，保留代码块（围栏内的 # 不算标题）。

    首标题之前的散文归到一个虚拟的 level=0 段（title 为空），
    否则「标题下的开场白」会被并进第一个段落，outline 时整段丢掉。
    """
    sections: List[Section] = []
    cur = Section(0, "", [])
    in_fence = False
    fence_mark = ""

    for line in body.split("\n"):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            mark = stripped[:3]
            if not in_fence:
                in_fence, fence_mark = True, mark
            elif stripped.startswith(fence_mark):
                in_fence = False
            cur.lines.append(line)
            continue

        if not in_fence and stripped.startswith("#"):
            hashes = len(stripped) - len(stripped.lstrip("#"))
            if 1 <= hashes <= 6 and stripped[hashes:hashes + 1] in (" ", ""):
                if cur.lines and "\n".join(cur.lines).strip():
                    sections.append(cur)
                cur = Section(hashes, stripped[hashes:].strip(), [line])
                continue

        cur.lines.append(line)

    if cur.lines and "\n".join(cur.lines).strip():
        sections.append(cur)
    return sections


def _join(sections: List[Section]) -> str:
    return "\n".join(s.text for s in sections).strip() + "\n"


def trim(text: str) -> str:
    """L1：丢掉 flex 段（示例/历史/附录），保留 core 与 neutral。"""
    secs = split_sections(text)
    kept = [s for s in secs if s.kind != "flex"]
    if not kept:
        return text
    return _join(kept)


def outline(text: str) -> str:
    """L2：每个标题保留，该段只留「首句 + 首条内容」。

    三个必须做对的点：

    1. **不能直接 body[:2]**：段落头两行常常是空行或代码块围栏，
       截出来就是「## 示例」后面跟个孤零零的 ```，模型会接着写代码。
    2. **遍历全部段落，包括 flex 段**。outline 的语义是「保留结构」，
       如果把「示例/历史」整段删掉，结构就没了——那是 trim 的语义。
    3. **结果不能比 trim 长**。标题保留了、正文删光了，反而更难读；
       出现这种情况直接退回 trim（保持四级水位单调）。
    """
    secs = split_sections(text)
    out: List[Section] = []
    for s in secs:
        if s.level == 0:
            body = [ln for ln in s.lines
                    if ln.strip() and not ln.strip().startswith(("```", "~~~"))]
            out.append(Section(0, "", body[:1]))
            continue
        body = [ln for ln in s.lines[1:]
                if ln.strip() and not ln.strip().startswith(("```", "~~~"))]
        out.append(Section(s.level, s.title, [s.lines[0]] + body[:1]))

    candidate = _join(out)
    trimmed = trim(text)
    # 结构精简有可能因空行重排而比 trim 长，取更短的那个
    return candidate if len(candidate) < len(trimmed) else trimmed


def head(text: str, description: str = "") -> str:
    """L3：只剩一句描述。

    优先用 front-matter 的 description；没有时退到「文首无标题段」，
    而不是整篇第一段——第一段往往是 `# 标题` 这一行，拿它当描述等于没压缩。
    """
    d = tokencount.collapse_ws(description or "")
    if d:
        return d + "\n"

    secs = split_sections(text)
    for s in secs:
        if s.level not in (0, 1):
            continue
        # level 1 段的首行是标题本身，跳过；level 0 段没有标题行
        body = s.lines[1:] if s.level == 1 else s.lines
        body = [ln for ln in body if not ln.strip().startswith(("```", "~~~"))]
        candidate = tokencount.collapse_ws(" ".join(body))
        if candidate:
            return candidate[:200] + "\n"

    # 全篇都是标题（纯大纲），退到第一个标题
    for s in secs:
        if s.title:
            return s.title + "\n"
    # 兜底：200 字符截断，保证 head 永远是最紧的一档。
    # 不截断的话，一段没有标题、没有空行的 40000 字文本会「压缩」成
    # 40000 字，预算层认为降级无效，最终要么死循环要么放弃。
    fallback = tokencount.collapse_ws(text)[:200] or "(无描述)"
    return fallback + "\n"


def truncate(text: str, limit_chars: int) -> str:
    """硬截断（最后手段）。只在 `allow_below_min` 时用。

    按**字符**而不是字节截，避免把 UTF-8 多字节字符劈开；
    末尾补省略号，让模型知道「这里还有内容」，而不是以为文件就这么短。
    """
    if limit_chars <= 0:
        return ""
    flat = tokencount.collapse_ws(text)
    if len(flat) <= limit_chars:
        return flat + "\n"
    return flat[:max(1, limit_chars - 1)].rstrip() + "…\n"


def degrade(text: str, level: str, description: str = "") -> str:
    """按水位降级。保证 lengths(full) >= lengths(trim) >= lengths(outline) >= lengths(head)。"""
    if level == "full":
        return text
    if level == "trim":
        out = trim(text)
    elif level == "outline":
        out = outline(trim(text) if len(text) > 2000 else text)
    else:
        out = head(text, description)
    # 兜底单调性：任何一级都不能比上一级更长（结构化简有时会因空行变化反向膨胀）
    return out if len(out) <= len(text) else head(text, description)


# ---------------------------------------------------------------------------
# 分配
# ---------------------------------------------------------------------------

class Allocation:
    __slots__ = ("items", "budget", "used", "reserved", "strategy",
                 "actions", "overflow", "warnings")

    def __init__(self) -> None:
        self.items: List[BudgetItem] = []
        self.budget = 0
        self.used = 0
        self.reserved = 0
        self.strategy = "shrink-flex"
        self.actions: List[Dict[str, Any]] = []
        self.overflow: List[str] = []
        self.warnings: List[str] = []

    @property
    def available(self) -> int:
        return max(0, self.budget - self.reserved)

    @property
    def headroom(self) -> int:
        return self.available - self.used

    def to_dict(self) -> Dict[str, Any]:
        return {
            "budget": self.budget,
            "reserved": self.reserved,
            "available": self.available,
            "used": self.used,
            "headroom": self.headroom,
            "strategy": self.strategy,
            "actions": [dict(a) for a in self.actions],
            "overflow": list(self.overflow),
            "warnings": list(self.warnings),
        }


def allocate(items: List[BudgetItem], cfg: Dict[str, Any]) -> Allocation:
    """按配置分配预算，必要时降级。"""
    b = cfg.get("budget") or {}
    res = b.get("reserve") or {}
    alloc = Allocation()
    alloc.budget = int(b.get("total", 60000))
    alloc.reserved = int(res.get("system", 0)) + int(res.get("tools", 0)) + \
        int(res.get("output", 0))
    alloc.strategy = str(b.get("strategy", "shrink-flex"))
    alloc.items = list(items)
    alloc.used = sum(i.cost for i in items)

    if alloc.used <= alloc.available:
        return alloc

    if alloc.strategy == "fail":
        raise BudgetOverflow(
            "预算不足：需要 %d tokens，可用 %d" % (alloc.used, alloc.available),
            needed=alloc.used, available=alloc.available)

    min_lines = int(b.get("min_shrink_lines", 3))
    target = alloc.available

    # --- 第一轮：只降级弹性项（optional 或非 always）--------------------
    candidates = _shrink_order(alloc.items, allow_hard=False)
    for item in candidates:
        if alloc.used <= target:
            break
        _step_down(item, alloc, target, min_lines, allow_below_min=False)

    # --- 第二轮：允许把全部项压到 head ---------------------------------
    if alloc.used > target and alloc.strategy == "shrink-all":
        for item in _shrink_order(alloc.items, allow_hard=True):
            if alloc.used <= target:
                break
            _step_down(item, alloc, target, min_lines, allow_below_min=True)

    if alloc.used > target:
        # 到了这一步只能如实报告：硬上限不能突破，否则模型直接 400
        over = alloc.used - target
        alloc.overflow.append(
            "仍超出 %d tokens（可用 %d，实际 %d）" % (over, target, alloc.used))
        raise BudgetImpossible(
            "必需内容已超出预算 %d tokens。建议：调大 budget.total / "
            "减少 always_apply 的 skill / 把长文档拆成 references"
            % over, over=over, available=target)

    return alloc


def _shrink_order(items: List[BudgetItem], allow_hard: bool) -> List[BudgetItem]:
    """降级顺序：先 optional，再 cost 大的，最后 priority 低的。

    先砍大的收益最明显（省一次降级就能腾出空间），
    但**不能先砍 always 的**——它通常是安全规则，砍了比超预算更危险。
    """
    def key(i: BudgetItem) -> Tuple[int, int, int]:
        return (
            0 if i.optional else 1,
            -i.cost,
            i.priority,
        )

    pool = [i for i in items if i.level != "head"]
    if allow_hard:
        return sorted(pool, key=key)
    return sorted([i for i in pool if i.optional], key=key)


def _step_down(item: BudgetItem, alloc: Allocation, target: int,
               min_lines: int, allow_below_min: bool) -> None:
    """把一个 item 降到「下一级」；如果省得不够，继续往下走。

    关键细节：降一级省下的量可能远小于目标缺口（比如从 1563 降到 41 省了
    1522，但那一级之前只省 30）。所以不能「降一级就退出」，
    要一路降到 `used <= target`，中途受 min_lines 与 optional 约束。
    """
    before = item.cost
    idx = LEVELS.index(item.level)
    while idx + 1 < len(LEVELS):
        nxt = LEVELS[idx + 1]
        if nxt == "head" and not (allow_below_min or item.optional):
            break
        prev_text = item.text
        new_text = degrade(item.text, nxt, item.stats.get("description", ""))
        lines = tokencount.lines_of(new_text)
        if lines < min_lines and not (allow_below_min or item.optional):
            break

        prev_level = item.level
        prev_cost = item.cost
        item.apply(nxt, new_text)
        if item.cost >= prev_cost:
            # 这一级压不动（内容本来就短，或化简后反而更长）：
            # 回滚并继续往下一级，否则「降到 head 仍超预算」会静默通过，
            # 调用方以为没问题，实际模型收到的是超长上下文。
            item.apply(prev_level, prev_text)
            idx += 1
            continue

        alloc.used -= (prev_cost - item.cost)
        alloc.actions.append({
            "key": item.key,
            "from": prev_level,
            "to": nxt,
            "saved": prev_cost - item.cost,
        })
        before = item.cost
        idx = LEVELS.index(nxt)
        if alloc.used <= target:
            return


def simulate(items: List[BudgetItem], cfg: Dict[str, Any]) -> Allocation:
    """试算（不抛异常），给 `ctxport budget --dry` 用。"""
    snapshot = [(i.key, i.cost, i.level, i.text) for i in items]
    try:
        alloc = allocate([_clone(i) for i in items], cfg)
        return alloc
    except (BudgetOverflow, BudgetImpossible) as exc:
        alloc = Allocation()
        alloc.strategy = str((cfg.get("budget") or {}).get("strategy", "?"))
        alloc.overflow.append(str(exc))
        return alloc
    finally:
        for item, (key, cost, level, text) in zip(items, snapshot):
            item.cost, item.level, item.text = cost, level, text


def _clone(item: BudgetItem) -> BudgetItem:
    c = BudgetItem(item.key, item.kind, item.text, item.priority, item.optional)
    c.level = item.level
    c.stats = dict(item.stats)
    return c


def report(alloc: Allocation) -> List[str]:
    lines = [
        "预算 总量 %d / 预留 %d / 可用 %d / 已用 %d / 余量 %d"
        % (alloc.budget, alloc.reserved, alloc.available, alloc.used,
           alloc.headroom),
        "策略 %s" % alloc.strategy,
    ]
    if alloc.actions:
        lines.append("降级动作 %d 次:" % len(alloc.actions))
        for a in alloc.actions:
            lines.append("  - %-32s %s -> %s 省 %d"
                         % (a["key"], a["from"], a["to"], a["saved"]))
    else:
        lines.append("无需降级")
    return lines


def by_kind(items: Iterable[BudgetItem]) -> Dict[str, Dict[str, int]]:
    out: Dict[str, Dict[str, int]] = {}
    for i in items:
        slot = out.setdefault(i.kind, {"count": 0, "cost": 0, "original": 0})
        slot["count"] += 1
        slot["cost"] += i.cost
        slot["original"] += i.original_cost
    return out
