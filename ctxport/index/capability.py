"""能力门控。

「能力」在这里的定义很窄：**某个 skill 需要的东西，当前 workspace 里有没有**。
比如：
    requires_capabilities: [sql_exec]     需要能执行 SQL
    requires_tools: [db.query]            需要某个具体工具

为什么这件事必须显式做：
  没有门控时，缺能力的那一步会被静默跳过。模型拿到的上下文看起来完整，
  但少了一段关键步骤，于是它开始「合理推测」——这是最难归因的失败。

策略三档（`capabilities.unknown_policy`）：
  error    缺能力直接报错退出（生产推荐）
  warn     装载但打标记，输出里带一条 degraded 说明
  ignore   静默放行（只在调试时用）
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Set, Tuple


class GateResult:
    __slots__ = ("blocked", "degraded", "notes", "provided")

    def __init__(self) -> None:
        self.blocked: List[str] = []
        self.degraded: List[str] = []
        self.notes: List[Dict[str, Any]] = []
        self.provided: Set[str] = set()

    @property
    def ok(self) -> bool:
        return not self.blocked

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "blocked": list(self.blocked),
            "degraded": list(self.degraded),
            "notes": [dict(n) for n in self.notes],
            "provided": sorted(self.provided),
        }


def evaluate(skill_id: str, requires_caps: Iterable[str],
             requires_tools: Iterable[str],
             provided_caps: Set[str], provided_tools: Set[str],
             policy: str = "warn") -> Tuple[List[str], List[str]]:
    """返回 (blocked, degraded) 两类问题描述。"""
    blocked: List[str] = []
    degraded: List[str] = []

    for cap in requires_caps or []:
        if str(cap) in provided_caps:
            continue
        msg = "%s 需要能力 %r，但 workspace 里没有提供方" % (skill_id, cap)
        (blocked if policy == "error" else degraded).append(msg)

    for tool in requires_tools or []:
        if str(tool) in provided_tools:
            continue
        msg = "%s 需要工具 %r，但工具清单里没有" % (skill_id, tool)
        (blocked if policy == "error" else degraded).append(msg)

    return blocked, degraded


def gate(selection: Iterable[Any], provided_caps: Set[str],
         provided_tools: Set[str], policy: str = "warn") -> GateResult:
    """对整批已选 skill 做一次门控。"""
    res = GateResult()
    res.provided = set(provided_caps)
    for sk in selection:
        blocked, degraded = evaluate(
            getattr(sk, "id", str(sk)),
            getattr(sk, "requires_capabilities", []) or [],
            getattr(sk, "requires_tools", []) or [],
            provided_caps, provided_tools, policy)
        res.blocked.extend(blocked)
        res.degraded.extend(degraded)
        if blocked or degraded:
            res.notes.append({
                "skill": getattr(sk, "id", str(sk)),
                "blocked": blocked,
                "degraded": degraded,
            })
    return res


def declared_but_unused(provided_caps: Set[str],
                        selections: Iterable[Any]) -> List[str]:
    """提供了但没人用的能力——告诉作者「这条声明可以删了」。"""
    used: Set[str] = set()
    for sk in selections:
        used.update(str(c) for c in (getattr(sk, "requires_capabilities", []) or []))
    return sorted(provided_caps - used)


def matrix(available: Dict[str, List[str]],
           demands: Dict[str, List[str]]) -> List[Dict[str, Any]]:
    """能力矩阵：cap -> 提供方 / 需求方 / 缺口。

    `ctxport capabilities --matrix` 直接输出这个。
    缺口那一列是重点：只有需求方没有提供方的能力，等于永远被跳过。
    """
    keys = sorted(set(available) | set(demands))
    out = []
    for cap in keys:
        owners = sorted(set(available.get(cap, [])))
        users = sorted(set(demands.get(cap, [])))
        out.append({
            "capability": cap,
            "providers": owners,
            "consumers": users,
            "status": "ok" if owners else ("missing" if users else "unused"),
        })
    return out


def missing(matrix_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [r for r in matrix_rows if r["status"] == "missing"]


def policy_from_config(cfg: Dict[str, Any]) -> str:
    c = cfg.get("capabilities") or {}
    p = str(c.get("unknown_policy") or "warn")
    if p not in ("error", "warn", "ignore"):
        return "warn"
    return p
