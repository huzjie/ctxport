"""遥测：事件、指标、追踪。

约束：**不引入任何第三方 SDK**，输出就是一行行 JSON（NDJSON）。
理由很实在——上下文装载是构建期工具，跑在 CI 里；
在构建脚本里加一个 OTel SDK，启动开销比编译本身还大。

三种事件类型，对应三个不同的消费方：
    plan.compile    给 CI 看：这次编译用了多少预算、降级了几次
    plan.gate       给值班看：哪些能力缺口被拦了
    gateway.request 给容量规划看：QPS、命中率、p99
"""

from __future__ import annotations

import json
import os
import sys
from collections import deque
from typing import Any, Deque, Dict, Iterable, List, Optional

from ctxport.util import hashing


class Event:
    __slots__ = ("kind", "data", "ts_ns")

    def __init__(self, kind: str, data: Dict[str, Any], ts_ns: int = 0) -> None:
        self.kind = kind
        self.data = data
        self.ts_ns = ts_ns

    def to_line(self) -> str:
        payload = {"kind": self.kind}
        payload.update(self.data)
        if self.ts_ns:
            payload["ts_ns"] = self.ts_ns
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)

    def __repr__(self) -> str:      # pragma: no cover
        return "<Event %s>" % self.kind


class Recorder:
    """内存环形缓冲 + 可选落盘。"""

    def __init__(self, capacity: int = 500, sink: Optional[str] = None,
                 enabled: bool = True) -> None:
        self.capacity = max(1, capacity)
        self.enabled = enabled
        self.events: Deque[Event] = deque(maxlen=self.capacity)
        self.sink = sink
        self.counts: Dict[str, int] = {}

    def emit(self, kind: str, **fields: Any) -> Optional[Event]:
        if not self.enabled:
            return None
        ev = Event(kind, fields)
        self.events.append(ev)
        self.counts[kind] = self.counts.get(kind, 0) + 1
        if self.sink:
            try:
                with open(self.sink, "a", encoding="utf-8") as f:
                    f.write(ev.to_line() + "\n")
            except OSError:
                # 遥测失败绝不能影响主流程
                pass
        return ev

    def drain(self) -> List[Event]:
        out = list(self.events)
        self.events.clear()
        return out

    def snapshot(self) -> Dict[str, Any]:
        return {"counts": dict(self.counts),
                "buffered": len(self.events),
                "capacity": self.capacity}

    def recent(self, n: int = 20) -> List[str]:
        return [e.to_line() for e in list(self.events)[-n:]]


def plan_event(plan: Dict[str, Any]) -> Event:
    """把一份 plan 收敛成一条紧凑事件。"""
    budget = plan.get("budget") or {}
    return Event("plan.compile", {
        "fingerprint": plan.get("context_fingerprint", ""),
        "budget_used": budget.get("used", 0),
        "budget_available": budget.get("available", 0),
        "degraded": len(budget.get("actions") or []),
        "skills": ((plan.get("stats") or {}).get("skills_selected", 0)),
        "warnings": len(plan.get("warnings") or []),
        "query_fp": hashing.short(str(plan.get("query") or "")),
    })


def gate_event(gate: Dict[str, Any]) -> Event:
    return Event("plan.gate", {
        "ok": bool(gate.get("ok")),
        "blocked": len(gate.get("blocked") or []),
        "degraded": len(gate.get("degraded") or []),
        "provided": len(gate.get("provided") or []),
    })


# ---------------------------------------------------------------------------
# 指标（Prometheus 文本格式）
# ---------------------------------------------------------------------------

_HELP = {
    "ctxport_compile_total": "编译次数",
    "ctxport_compile_errors_total": "编译失败次数",
    "ctxport_budget_used_tokens": "上次编译占用的 token 数",
    "ctxport_budget_headroom_tokens": "上次编译的 token 余量",
    "ctxport_skills_selected": "上次编译选中的技能数",
    "ctxport_tools_available": "可用工具数",
    "ctxport_degraded_total": "内容被降级的次数",
    "ctxport_gate_blocked_total": "被能力门控拦截的次数",
    "ctxport_gateway_requests_total": "网关请求数",
    "ctxport_gateway_cache_hit_total": "网关缓存命中数",
    "ctxport_gateway_cache_miss_total": "网关缓存未命中数",
    "ctxport_context_fingerprint_info": "最近一次上下文的指纹（label）",
}


class Metrics:
    """极简计数器 + gauge。序列化成 Prometheus 文本。"""

    def __init__(self) -> None:
        self.counters: Dict[str, float] = {}
        self.gauges: Dict[str, float] = {}
        self.labels: Dict[str, str] = {}

    def inc(self, name: str, n: float = 1.0,
            **labels: str) -> None:
        key = _key(name, labels)
        self.counters[key] = self.counters.get(key, 0.0) + n

    def set(self, name: str, value: float, **labels: str) -> None:
        self.gauges[_key(name, labels)] = float(value)

    def observe_plan(self, plan: Dict[str, Any]) -> None:
        budget = plan.get("budget") or {}
        stats = plan.get("stats") or {}
        self.inc("ctxport_compile_total")
        if plan.get("warnings"):
            self.inc("ctxport_compile_errors_total")
        self.set("ctxport_budget_used_tokens", budget.get("used", 0))
        self.set("ctxport_budget_headroom_tokens", budget.get("headroom", 0))
        self.set("ctxport_skills_selected", stats.get("skills_selected", 0))
        self.set("ctxport_tools_available", stats.get("tools_found", 0))
        self.inc("ctxport_degraded_total",
                 len(budget.get("actions") or []))
        gate = plan.get("gate") or {}
        if not gate.get("ok", True):
            self.inc("ctxport_gate_blocked_total",
                     len(gate.get("blocked") or []))
        fp = plan.get("context_fingerprint")
        if fp:
            self.labels["fp"] = str(fp)

    def render(self, fmt: str = "prometheus") -> str:
        if fmt == "json":
            return json.dumps({"counters": self.counters,
                               "gauges": self.gauges,
                               "labels": self.labels},
                              ensure_ascii=False, sort_keys=True, indent=2)
        lines: List[str] = []
        for key in sorted(self.counters):
            name, labels = _split(key)
            if name in _HELP:
                lines.append("# HELP %s %s" % (name, _HELP[name]))
                lines.append("# TYPE %s counter" % name)
                _HELP.pop(name, None)
            lines.append(_fmt_line(name, labels, self.counters[key]))
        for key in sorted(self.gauges):
            name, labels = _split(key)
            lines.append(_fmt_line(name, labels, self.gauges[key]))
        if "fp" in self.labels:
            lines.append('ctxport_context_fingerprint_info{fp="%s"} 1'
                         % self.labels["fp"])
        return "\n".join(lines) + "\n"


def _key(name: str, labels: Dict[str, str]) -> str:
    if not labels:
        return name
    parts = ",".join('%s="%s"' % (k, v) for k, v in sorted(labels.items()))
    return "%s{%s}" % (name, parts)


def _split(key: str) -> tuple:
    if "{" not in key:
        return key, ""
    name, rest = key.split("{", 1)
    return name, rest.rstrip("}")


def _fmt_line(name: str, labels: str, value: float) -> str:
    if labels:
        return "%s{%s} %s" % (name, labels, _num(value))
    return "%s %s" % (name, _num(value))


def _num(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else "%.6g" % v


# ---------------------------------------------------------------------------
# 追踪（极简 span 树）
# ---------------------------------------------------------------------------

class Span:
    __slots__ = ("name", "children", "attrs", "duration_ms", "started")

    def __init__(self, name: str) -> None:
        import time
        self.name = name
        self.children: List["Span"] = []
        self.attrs: Dict[str, Any] = {}
        self.duration_ms = 0
        self.started = time.monotonic()

    def child(self, name: str) -> "Span":
        s = Span(name)
        self.children.append(s)
        return s

    def end(self) -> None:
        import time
        self.duration_ms = int((time.monotonic() - self.started) * 1000)

    def to_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "ms": self.duration_ms,
                "attrs": dict(self.attrs),
                "children": [c.to_dict() for c in self.children]}

    def render(self, indent: int = 0) -> List[str]:
        out = ["%s%s (%dms)" % ("  " * indent, self.name, self.duration_ms)]
        for k in sorted(self.attrs):
            out.append("%s  %s = %s" % ("  " * indent, k, self.attrs[k]))
        for c in self.children:
            out.extend(c.render(indent + 1))
        return out


def trace_plan(plan: Dict[str, Any]) -> Span:
    """从 plan 反推一个 span 树。用于 `ctxport trace`。"""
    root = Span("compile")
    root.attrs = {
        "workspace": (plan.get("workspace") or {}).get("cwd"),
        "skills_selected": (plan.get("stats") or {}).get("skills_selected"),
    }
    budget = plan.get("budget") or {}
    b = root.child("budget")
    b.attrs = {"used": budget.get("used"), "available": budget.get("available"),
               "actions": len(budget.get("actions") or [])}

    for item in plan.get("items") or []:
        s = root.child("item:%s" % item.get("key"))
        s.attrs = {"kind": item.get("kind"), "level": item.get("level"),
                   "cost": item.get("cost")}
        s.end()
    b.end()
    root.end()
    return root
