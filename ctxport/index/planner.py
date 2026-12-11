"""装载规划：决定「装哪些 skill、按什么顺序、为什么」。

排序键（这个顺序是从实战里调出来的，改动前请先看注释）：

    1. always_apply          常驻规则必须装，跟预算无关
    2. 触发分（降序）          跟当前任务的相关性
    3. priority（升序，小=高）  作者显式声明的优先级
    4. 依赖层级（升序）        被依赖的先生效
    5. id（升序）              保证任何机器上结果一致

为什么第 2 在第 3 前面：
  实测中最常见的抱怨是「我明明写了 always 的 skill 没进来，反而装了一个
  八百年不用的」。原因就是纯按 priority 排序。相关性必须压过静态优先级，
  除非作者把 priority 设到 < 10（视为强制）。

硬规则（不随配置变化）：
  - 依赖闭包内的 skill 不允许因为预算被剔除；只能缩内容（见 budget 层）
  - 冲突声明（conflicts）里两边都命中时，保留分高的，另一个打 conflict 标记
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from ctxport.errors import ConfigRefError
from ctxport.index import dependency, trigger


class Selection:
    __slots__ = ("items", "order", "reasons", "conflicts", "graph_levels",
                 "query_hits")

    def __init__(self) -> None:
        self.items: List[Any] = []
        self.order: List[str] = []
        self.reasons: Dict[str, str] = {}
        self.conflicts: List[Dict[str, Any]] = []
        self.graph_levels: Dict[str, int] = {}
        self.query_hits: Dict[str, List[str]] = {}

    def ids(self) -> List[str]:
        return [getattr(x, "id", str(x)) for x in self.items]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "order": list(self.order),
            "reasons": dict(self.reasons),
            "conflicts": [dict(c) for c in self.conflicts],
            "graph_levels": dict(self.graph_levels),
            "query_hits": {k: list(v) for k, v in self.query_hits.items()},
        }

    def index_order(self) -> List[Any]:
        """输出顺序：按 order 重排 items。"""
        pos = {x: i for i, x in enumerate(self.order)}
        return sorted(self.items, key=lambda s: pos.get(getattr(s, "id", ""), 9999))


def _dep_map(skills: List[Any]) -> Dict[str, List[str]]:
    return {getattr(s, "id"): list(getattr(s, "dependencies", []) or [])
            for s in skills}


def build_graph(skills: List[Any], allow_external: bool = True) -> dependency.Graph:
    known = {getattr(s, "id") for s in skills}
    return dependency.build(_dep_map(skills), known=known,
                            allow_external=allow_external)


def resolve_conflicts(items: List[Any],
                      scores: Dict[str, int],
                      universe: Optional[List[Any]] = None
                      ) -> Tuple[List[Any], List[Dict[str, Any]]]:
    """按 conflicts 声明剔除低分的一方。

    冲突是**双向**语义：A 声明 conflicts:[B] 只说明「A 和 B 不能共存」，
    不说明 B 也必须反过来声明 A。真实配置里只写一边极其常见。
    所以这里建对称邻接，再从高分到低分贪心扫。

    传入 `universe`（全部候选）时，对「对手不在本次选中集合」的声明
    也会记一条 `inactive` 记录——不然声明看起来像没生效。
    """
    by_id = {getattr(s, "id"): s for s in items}
    all_ids = {getattr(s, "id"): s for s in (universe if universe is not None
                                             else items)}
    edges: Dict[str, Set[str]] = {sid: set() for sid in by_id}
    for sk in items:
        sid = getattr(sk, "id")
        for other in getattr(sk, "conflicts", []) or []:
            if other in by_id and other != sid:
                edges[sid].add(other)
                edges[other].add(sid)

    dropped: Set[str] = set()
    notes: List[Dict[str, Any]] = []

    for sid in sorted(by_id, key=lambda x: (-scores.get(x, 0), x)):
        if sid in dropped:
            continue
        for other in sorted(edges.get(sid, ())):
            if other in dropped or other == sid:
                continue
            a, b = scores.get(sid, 0), scores.get(other, 0)
            # 同分时按 id 定序，保证任何机器上结果一致
            if a > b or (a == b and sid < other):
                winner, loser = sid, other
            else:
                winner, loser = other, sid
            dropped.add(loser)
            notes.append({"winner": winner, "loser": loser,
                          "declared_by": sid})

    # 声明了对手但对手不在本次集合里 -> 记录为 inactive
    if universe is not None:
        for sk in items:
            sid = getattr(sk, "id")
            for other in getattr(sk, "conflicts", []) or []:
                if other in by_id:
                    continue
                exists = other in all_ids
                notes.append({
                    "winner": sid, "loser": other, "declared_by": sid,
                    "inactive": True,
                    "reason": ("对手存在但本次未被选中" if exists
                               else "对手技能不存在"),
                })

    return [s for s in items if getattr(s, "id") not in dropped], notes


def plan(skills: List[Any], cfg: Dict[str, Any],
         query: str = "",
         forced: Optional[Iterable[str]] = None,
         excluded: Optional[Iterable[str]] = None,
         max_items: Optional[int] = None) -> Selection:
    """核心规划函数。"""
    sk_cfg = cfg.get("skills") or {}
    mode = sk_cfg.get("mode", "index")
    depth = int(sk_cfg.get("dependency_depth", 2))
    tmode = sk_cfg.get("trigger_match", "keyword")
    auto = set(sk_cfg.get("auto_include") or [])
    exclude_set = {str(x) for x in (excluded or [])}
    forced_set = {str(x) for x in (forced or [])}

    sel = Selection()
    if mode == "none":
        return sel

    universe = [s for s in skills if getattr(s, "id") not in exclude_set]
    by_id = {getattr(s, "id"): s for s in universe}

    unknown_forced = sorted(forced_set - set(by_id))
    if unknown_forced:
        raise ConfigRefError("--include 指定了不存在的 skill: %s"
                             % ", ".join(unknown_forced))

    # --- 1. 打分 ----------------------------------------------------------
    scores: Dict[str, int] = {}
    for s in universe:
        sid = getattr(s, "id")
        s_score, hits = trigger.score(
            query, getattr(s, "triggers", []) or [],
            getattr(s, "keywords", []) or [], tmode) if query else (0, [])
        if hits:
            sel.query_hits[sid] = hits
        scores[sid] = s_score

    # --- 2. 根集合 --------------------------------------------------------
    roots: List[str] = []
    reasons: Dict[str, str] = {}

    for s in universe:
        sid = getattr(s, "id")
        always = bool(getattr(s, "always_apply", False)) and "always_apply" in auto
        if always:
            roots.append(sid)
            reasons[sid] = "always_apply"
        elif getattr(s, "priority", 100) < 10:
            roots.append(sid)
            reasons[sid] = "priority<10（强制）"

    for s in universe:
        sid = getattr(s, "id")
        if scores[sid] > 0 and sid not in reasons:
            roots.append(sid)
            reasons[sid] = "触发命中: %s" % ", ".join(sel.query_hits.get(sid, []))

    for sid in sorted(forced_set):
        if sid not in reasons:
            roots.append(sid)
            reasons[sid] = "--include 显式指定"

    if mode == "full":
        roots = [getattr(s, "id") for s in universe]
        for sid in roots:
            reasons.setdefault(sid, "mode=full")

    # --- 3. 依赖闭包 ------------------------------------------------------
    graph = build_graph(universe)
    cyc = dependency.detect_cycle(graph)
    if cyc:
        raise dependency.CycleDetected(cyc)

    levels = dependency.closure(graph, roots, depth)
    for sid, lv in levels.items():
        if sid not in reasons:
            reasons[sid] = "依赖（第 %d 层）" % lv
    sel.graph_levels = levels

    selected = [by_id[sid] for sid in levels if sid in by_id]

    # --- 4. 冲突 ----------------------------------------------------------
    # 冲突要和「在 workspace 里但没进闭包」的 skill 一起判：
    # 作者写 A conflicts B 时，如果 B 本来就没被选中，只剔掉 B 是空操作，
    # 于是 `conflicts` 字段看起来完全没生效——必须留下记录。
    selected, conflict_notes = resolve_conflicts(selected, scores, universe)
    sel.conflicts = conflict_notes

    # --- 5. 排序 ----------------------------------------------------------
    def sort_key(s: Any) -> Tuple[int, int, int, int, str]:
        sid = getattr(s, "id")
        return (
            0 if (getattr(s, "always_apply", False) or sid in forced_set) else 1,
            -scores.get(sid, 0),
            getattr(s, "priority", 100),
            levels.get(sid, 99),
            sid,
        )

    ordered = sorted(selected, key=sort_key)

    limit = max_items if max_items is not None else int(
        sk_cfg.get("max_index_entries", 80))
    if len(ordered) > limit:
        # 超限时不静默丢弃，而是打标：预算层还会再裁一次，两处都要能看见
        keep = ordered[:limit]
        dropped = ordered[limit:]
        for s in dropped:
            reasons.pop(getattr(s, "id"), None)
        sel.conflicts.append({
            "winner": None,
            "loser": None,
            "declared_by": None,
            "note": "max_index_entries=%d 截断，丢弃 %d 个: %s"
                    % (limit, len(dropped),
                       ", ".join(getattr(s, "id") for s in dropped)),
        })
        ordered = keep

    sel.items = ordered
    sel.order = [getattr(s, "id") for s in ordered]
    sel.reasons = {sid: reasons.get(sid, "未知") for sid in sel.order}
    return sel


def explain(sel: Selection) -> List[str]:
    """人读的规划说明。"""
    lines = ["装载顺序（%d 个）:" % len(sel.items)]
    for i, s in enumerate(sel.items, 1):
        sid = getattr(s, "id")
        lines.append("  %2d. %-28s %s" % (i, sid, sel.reasons.get(sid, "")))
    if sel.conflicts:
        lines.append("冲突/截断:")
        for c in sel.conflicts:
            if c.get("note"):
                lines.append("  - %s" % c["note"])
            else:
                lines.append("  - %s 胜出，%s 被剔除（由 %s 声明）"
                             % (c["winner"], c["loser"], c["declared_by"]))
    return lines


def demands(skills: Iterable[Any]) -> Dict[str, List[str]]:
    """把 skill 的能力需求聚成 cap -> [skill]。给能力矩阵用。"""
    out: Dict[str, List[str]] = {}
    for s in skills:
        for cap in (getattr(s, "requires_capabilities", []) or []):
            out.setdefault(str(cap), []).append(getattr(s, "id"))
    return out
