"""SKILL.md 的语义对象。

SKILL.md 是「可复用过程」的载体：一句摘要 + 触发条件 + 步骤正文。
它和 AGENTS.md 的分工要在代码里体现出来：

    AGENTS.md  常驻规则（短、稳定、always_apply）
    SKILL.md   按需过程（长、有触发条件、两阶段加载）

这正是 2026 年底那轮上下文膨胀讨论的核心结论：
把所有 SKILL 的正文都塞进系统提示，光定义就能吃掉 2~4 万 token；
正确做法是最外层只放索引（name + description + triggers），
需要时才装载正文。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ctxport.errors import ConfigSchemaError, SourceError
from ctxport.parser import frontmatter as fm
from ctxport.util import hashing, paths

class Skill:
    """一份 SKILL.md 的解析结果。"""

    __slots__ = (
        "id", "name", "description", "version", "rel_path", "abs_path",
        "triggers", "keywords", "dependencies", "conflicts", "priority",
        "always_apply", "requires_capabilities", "requires_tools",
        "budget_estimate", "files", "meta", "body", "fingerprint",
    )

    def __init__(self, **kw: Any) -> None:
        for slot in self.__slots__:
            setattr(self, slot, kw.get(slot))
        if self.files is None:
            self.files = []
        if self.meta is None:
            self.meta = {}

    # -- 分类 -------------------------------------------------------------

    @property
    def is_always(self) -> bool:
        return bool(self.always_apply)

    @property
    def is_triggered(self) -> bool:
        return bool(self.triggers or self.keywords)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "version": self.version,
            "path": self.rel_path,
            "triggers": list(self.triggers or []),
            "keywords": list(self.keywords or []),
            "dependencies": list(self.dependencies or []),
            "conflicts": list(self.conflicts or []),
            "priority": self.priority,
            "always_apply": self.is_always,
            "requires_capabilities": list(self.requires_capabilities or []),
            "requires_tools": list(self.requires_tools or []),
            "budget_estimate": self.budget_estimate,
            "files": list(self.files or []),
            "fingerprint": self.fingerprint,
        }

    def __repr__(self) -> str:  # pragma: no cover
        return "<Skill %s prio=%s always=%s>" % (
            self.id, self.priority, self.is_always)


def parse(text: str, rel_path: str, abs_path: str = "") -> Skill:
    """从 SKILL.md 文本构造 Skill。"""
    doc = fm.split(text)
    meta = doc.meta

    # 没有 id/name 时用「所在目录名」而不是文件名——
    # 全部技能都叫 SKILL.md，用文件名会退化成一群 "skill"，直接撞车。
    raw_id = meta.get("id") or meta.get("name") or _dir_name(rel_path)
    skill_id = _slug(str(raw_id))
    if not skill_id:
        raise ConfigSchemaError("SKILL 缺少可用 id: %s" % rel_path,
                                path=rel_path)

    description = str(meta.get("description") or "").strip()
    if not description:
        # 退而求其次：取正文第一段非标题行
        description = _first_paragraph(doc.body)

    triggers = [t.lower() for t in fm.coerce_list(meta.get("triggers"))]
    keywords = [t.lower() for t in fm.coerce_list(meta.get("keywords"))]
    deps = fm.coerce_list(meta.get("dependencies") or meta.get("requires"))
    conflicts = fm.coerce_list(meta.get("conflicts"))
    # 合并另一种常见写法 `conflicts_with`，两者语义相同。
    # 不合并的话，作者写了 conflicts_with 会完全静默失效——比报错更糟。
    conflicts += fm.coerce_list(meta.get("conflicts_with"))

    files = fm.coerce_list(meta.get("files"))
    # 相对 SKILL.md 所在目录归一
    base = paths.normalize(paths.normalize(rel_path) + "/..")
    resolved: List[str] = []
    for f in files:
        resolved.append(paths.join(base, f) if base not in (".", "") else
                        paths.normalize(f))

    return Skill(
        id=skill_id,
        name=str(meta.get("name") or skill_id),
        description=description,
        version=str(meta.get("version") or "0.0.0"),
        rel_path=paths.normalize(rel_path),
        abs_path=abs_path,
        triggers=triggers,
        keywords=keywords,
        dependencies=[_slug(str(d)) for d in deps],
        conflicts=[_slug(str(c)) for c in conflicts],
        priority=fm.coerce_int(meta.get("priority"), 100),
        always_apply=fm.coerce_bool(meta.get("always_apply"), False),
        requires_capabilities=fm.coerce_list(
            meta.get("requires_capabilities") or meta.get("capabilities")),
        requires_tools=fm.coerce_list(
            meta.get("requires_tools") or meta.get("tools")),
        budget_estimate=fm.coerce_int(
            meta.get("budget_estimate") or meta.get("budget"), 0),
        files=resolved,
        body=doc.body,
        meta=meta,
        fingerprint=hashing.short(fm.split(text).raw if doc.had_frontmatter
                                 else text, 16),
    )


def from_file(path: str, root: str = "") -> Skill:
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError as exc:
        raise SourceError("读取 SKILL.md 失败: %s" % exc, path=path) from None
    rel = paths.relpath(root, path) if root else path
    return parse(text, rel, path)


def _dir_name(rel_path: str) -> str:
    """取 SKILL.md 所在目录名。`a/SKILL.md` 的目录是 a；根目录则退回文件名。"""
    norm = paths.normalize(rel_path)
    parent = paths.normalize(norm + "/..")
    if parent in (".", "", "/"):
        return paths.stem_of(rel_path)
    return parent.split("/")[-1]


def _slug(raw: str) -> str:
    buf = []
    prev_dash = False
    for ch in raw.strip().lower():
        if ch.isalnum() or ch == "_":
            buf.append(ch)
            prev_dash = False
        elif not prev_dash:
            buf.append("-")
            prev_dash = True
    return "".join(buf).strip("-")


def _first_paragraph(body: str) -> str:
    from ctxport.util import tokencount
    for block in body.split("\n\n"):
        s = block.strip()
        if not s or s.startswith("#") or s.startswith("```"):
            continue
        return tokencount.collapse_ws(s)[:200]
    return ""


def validate(skill: Skill) -> List[str]:
    """单条 SKILL 的自检项，返回问题清单。"""
    problems: List[str] = []
    if not skill.description:
        problems.append("%s: 缺少 description（两阶段加载靠它做索引）" % skill.id)
    if len(skill.description) > 1024:
        problems.append("%s: description 超过 1024 字符，索引会膨胀" % skill.id)
    if skill.id in skill.dependencies:
        problems.append("%s: 依赖了自己" % skill.id)
    if skill.id in skill.conflicts:
        problems.append("%s: 与自己冲突（写法无意义，建议删掉）" % skill.id)
    if skill.budget_estimate < 0:
        problems.append("%s: budget_estimate 为负" % skill.id)
    return problems
