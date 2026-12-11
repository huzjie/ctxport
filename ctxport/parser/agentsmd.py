"""AGENTS.md 的作用域与继承。

语义（和 AGENTS.md 开放规范对齐，但把模糊处写死）：

  1. **就近覆盖**：越靠近工作目录的 AGENTS.md 优先级越高。
  2. **规则合并按 key**，不按文本：子文件写 `style: tabs` 会覆盖父文件的
     `style: spaces`，而不是两段都塞进去。
  3. **always_apply 是可继承的布尔**：父级设为 true，子级可以显式 false 关掉。
  4. **scope 必须命中工作目录**：`scope: [src/api/**]` 的 AGENTS.md
     只在 `src/api/...` 下生效。这条是防「一份 AGENTS.md 污染整棵树」。

继承链很容易写错的地方：`ancestors()` 返回的是「父目录路径」，
但真正要找的是「那些父目录里有没有 AGENTS.md」，两者别混。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ctxport.errors import SourceError
from ctxport.parser import frontmatter as fm
from ctxport.util import hashing, paths, globre


class AgentsDoc:
    """一份 AGENTS.md。"""

    __slots__ = ("rel_path", "root_rel", "depth", "meta", "body", "rules",
                 "scope", "always_apply", "priority", "fingerprint")

    def __init__(self, rel_path: str, meta: Dict[str, Any], body: str) -> None:
        self.rel_path = paths.normalize(rel_path)
        parent = paths.normalize(paths.normalize(rel_path) + "/..")
        self.depth = 0 if parent in (".", "") else parent.count("/") + 1
        self.root_rel = "" if parent in (".", "") else parent
        self.meta = meta
        self.body = body
        self.rules = _extract_rules(meta)
        self.scope = fm.coerce_list(meta.get("scope") or meta.get("applies_to"))
        self.always_apply = fm.coerce_bool(meta.get("always_apply"), True)
        self.priority = fm.coerce_int(meta.get("priority"), 100)
        self.fingerprint = hashing.short(body, 16)

    @property
    def name(self) -> str:
        return str(self.meta.get("name") or paths.stem_of(self.rel_path))

    def applies_to(self, target_dir: str) -> bool:
        """本文件的 scope 是否覆盖 target_dir（相对 root）。"""
        if not self.scope:
            return True
        d = paths.normalize(target_dir)
        probe = d if d not in (".", "") else "."
        for pat in self.scope:
            if globre.matches(pat, probe) or globre.matches(pat, probe + "/"):
                return True
            # 目录前缀语义：scope=src/api 应覆盖 src/api/v2
            if probe.startswith(pat.rstrip("/") + "/"):
                return True
        return False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "path": self.rel_path,
            "name": self.name,
            "depth": self.depth,
            "scope": list(self.scope),
            "always_apply": self.always_apply,
            "priority": self.priority,
            "rules": dict(self.rules),
            "fingerprint": self.fingerprint,
        }

    def __repr__(self) -> str:  # pragma: no cover
        return "<AgentsDoc %s depth=%d rules=%d>" % (
            self.rel_path, self.depth, len(self.rules))


def parse(text: str, rel_path: str) -> AgentsDoc:
    doc = fm.split(text)
    meta = doc.meta
    return AgentsDoc(rel_path, meta, doc.body)


def from_file(path: str, root: str = "") -> AgentsDoc:
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError as exc:
        raise SourceError("读取 AGENTS.md 失败: %s" % exc, path=path) from None
    rel = paths.relpath(root, path) if root else path
    return parse(text, rel)


def _extract_rules(meta: Dict[str, Any]) -> Dict[str, Any]:
    """把 front-matter 里除元信息外的键都当成「规则」。

    这样作者可以直接写
        style: tabs
        max_line: 100
    而不用套一层 rules:。
    同时支持显式 rules: 块，块内优先。
    """
    reserved = {
        "name", "description", "scope", "applies_to", "always_apply",
        "priority", "version", "tags", "rules", "agents", "skills",
    }
    rules: Dict[str, Any] = {}
    for k, v in meta.items():
        if k in reserved:
            continue
        rules[k] = v
    explicit = meta.get("rules")
    if isinstance(explicit, dict):
        for k, v in explicit.items():
            rules[str(k).replace("-", "_")] = v
    return rules


class InheritanceChain:
    """一条从根到叶的继承链，负责合并。"""

    def __init__(self, docs: List[AgentsDoc]) -> None:
        # 远 -> 近
        self.docs = sorted(docs, key=lambda d: (d.depth, d.rel_path))

    def merged_rules(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for d in self.docs:
            out.update(d.rules)
        return out

    def merged_always(self) -> bool:
        val = True
        for d in self.docs:
            val = d.always_apply
        return val

    def bodies(self) -> List[Dict[str, str]]:
        """近的在前，方便模板里先渲染高优先级规则。"""
        return [{"name": d.name, "path": d.rel_path, "body": d.body.strip()}
                for d in reversed(self.docs)]

    def covering(self, target_dir: str) -> List[AgentsDoc]:
        return [d for d in self.docs if d.applies_to(target_dir)]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chain": [d.to_dict() for d in self.docs],
            "merged_always": self.merged_always(),
            "rule_keys": sorted(self.merged_rules().keys()),
        }


def detect_conflicts(docs: List[AgentsDoc]) -> List[Dict[str, Any]]:
    """同一规则 key 在不同层级给了不同值——这是要人看的地方。

    不报错（覆盖是合法语义），但要打进计划里，
    否则「我明明在子目录改了 style，怎么没生效」永远查不出来。
    """
    seen: Dict[str, List[Dict[str, Any]]] = {}
    for d in docs:
        for k, v in d.rules.items():
            seen.setdefault(k, []).append(
                {"path": d.rel_path, "value": v})

    out: List[Dict[str, Any]] = []
    for key in sorted(seen):
        entries = seen[key]
        values = {repr(e["value"]) for e in entries}
        if len(values) > 1:
            out.append({
                "key": key,
                "winner": entries[-1]["path"],
                "sources": entries,
            })
    return out
