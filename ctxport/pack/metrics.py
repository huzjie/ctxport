# -*- coding: utf-8 -*-
"""装载度量：懒装载到底省了多少。

一个「省 token」的方案如果不给数字，就永远只是概念。这个模块负责把
「省了多少」算成可汇报、可对比、可做回归的指标。

**口径比数字重要**。这里只允许一个口径，写死在代码里：

    索引态基准（baseline_index）
        = 所有已知包压成索引行 + 被选中包的 must 片段 + 被丢弃片段的体积
          （即：如果不用懒装载，这些内容也会被整体塞进去）

    实际成本（actual）
        = 索引行 + 实际装载进上下文的片段体积

    saved = baseline_index - actual

为什么这样定：只统计「本来会进上下文、但因为按需装载而没进」的部分。
把「本来就不需要的包」算进收益会让数字虚高一个数量级，
评审时一眼就能被看穿，整个方案的可信度一起丢掉。
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional

from .model import KIND_MUST, Pack

# 基准口径，出现第二个口径时必须显式加枚举，不能悄悄改
BASELINE_INDEX = "index"    # 对比「全量正文塞索引」
BASELINE_FULL = "full"      # 对比「选中的包全部全文装载"


class LoadEvent:
    """一次装载的原始记录。字段全是可核验的原始计数，不带推论值。"""

    __slots__ = ("pack_id", "budget", "loaded_frags", "dropped_frags",
                 "tokens", "index_tokens", "dropped_tokens", "reason", "hit")

    def __init__(self, pack_id: str, budget: int,
                 loaded_frags: int, dropped_frags: int,
                 tokens: int, index_tokens: int,
                 dropped_tokens: int = 0,
                 reason: str = "", hit: bool = True) -> None:
        self.pack_id = pack_id
        self.budget = int(budget)
        self.loaded_frags = int(loaded_frags)
        self.dropped_frags = int(dropped_frags)
        self.tokens = int(tokens)
        self.index_tokens = int(index_tokens)
        self.dropped_tokens = int(dropped_tokens)
        self.reason = reason
        self.hit = bool(hit)

    def to_dict(self) -> Dict[str, object]:
        return {
            "pack": self.pack_id,
            "budget": self.budget,
            "loaded_frags": self.loaded_frags,
            "dropped_frags": self.dropped_frags,
            "tokens": self.tokens,
            "index_tokens": self.index_tokens,
            "dropped_tokens": self.dropped_tokens,
            "reason": self.reason,
            "hit": self.hit,
        }


class LoadReport:
    """装载事件集合 + 汇总。"""

    def __init__(self) -> None:
        self.events: List[LoadEvent] = []

    def add(self, ev: LoadEvent) -> None:
        self.events.append(ev)

    def record(self, pack: Pack, *, loaded_tokens: int,
               dropped_tokens: int = 0, budget: int = 0,
               loaded_frags: int = 0, dropped_frags: int = 0,
               index_tokens: Optional[int] = None,
               reason: str = "",
               hit: bool = True) -> LoadEvent:
        ev = LoadEvent(
            pack_id=pack.pack_id,
            budget=budget or pack.tokens,
            loaded_frags=loaded_frags or len(pack.fragments),
            dropped_frags=dropped_frags,
            tokens=loaded_tokens,
            index_tokens=(index_tokens if index_tokens is not None
                          else index_cost(pack)),
            dropped_tokens=dropped_tokens,
            reason=reason,
            hit=hit,
        )
        self.add(ev)
        return ev

    # -- 汇总 -------------------------------------------------------------

    @property
    def total_tokens(self) -> int:
        return sum(e.tokens for e in self.events)

    @property
    def index_tokens(self) -> int:
        """已知包的索引成本（同一包多次装载只算一次索引）。"""
        seen: Dict[str, int] = {}
        for e in self.events:
            seen[e.pack_id] = e.index_tokens
        return sum(seen.values())

    @property
    def dropped_tokens(self) -> int:
        return sum(e.dropped_tokens for e in self.events)

    @property
    def hits(self) -> int:
        return sum(1 for e in self.events if e.hit)

    def summary(self) -> Dict[str, object]:
        n = len(self.events)
        return {
            "loads": n,
            "unique_packs": len({e.pack_id for e in self.events}),
            "tokens": self.total_tokens,
            "index_tokens": self.index_tokens,
            "dropped_tokens": self.dropped_tokens,
            "hit_rate": round(self.hits / n, 3) if n else 0.0,
            "avg_tokens": round(self.total_tokens / n, 1) if n else 0.0,
            "per_pack": [e.to_dict() for e in self.events],
        }

    def savings(self, vs: str = BASELINE_INDEX) -> Dict[str, float]:
        """相对某个基准省了多少。两个基准都给，不同旧实现对不同对象。"""
        actual = self.total_tokens + self.index_tokens
        if vs == BASELINE_INDEX:
            base = self.total_tokens + self.dropped_tokens + self.index_tokens
        elif vs == BASELINE_FULL:
            base = self.total_tokens + self.dropped_tokens + sum(
                e.index_tokens * 0 for e in self.events)
        else:
            raise ValueError("未知基准 %r（可用：%s / %s）"
                             % (vs, BASELINE_INDEX, BASELINE_FULL))
        base = max(base, actual, 1)
        return {
            "baseline": float(base),
            "actual": float(actual),
            "saved": float(base - actual),
            "ratio": round(1.0 - actual / base, 3),
        }


# ---------------------------------------------------------------------------
# 估算（不真跑装载）
# ---------------------------------------------------------------------------

def index_cost(pack: Pack, detail: str = "brief") -> int:
    """把包压成索引行要多少 token。

    简化估算：brief = 名字 + 一句话（约 12 token 基础开销）；
    full = brief + 首段摘要的比例；none = 0。
    这里刻意不做精确分词 —— 索引成本的绝对误差对结论没有影响，
    量级才是要给出的东西。
    """
    if detail == "none":
        return 0
    base = 12 + max(1, len(pack.pack_id) // 4)
    if detail == "brief":
        return base
    desc = pack.fragments[0].heading if pack.fragments else ""
    return base + max(4, len(desc) // 2) + pack.tokens // 10


def estimate_savings(packs: Iterable[Pack], *, selected: int = 1,
                     budget: int = 4000,
                     detail: str = "brief") -> Dict[str, object]:
    """不真跑装载，先估一下这套方案的收益。

    用途：给「要不要上懒装载」一个数量级答案。一旦算出
    「索引态 3k / 全文态 90k / 按需 12k」，方案讨论就可以结束。
    """
    plist = list(packs)
    if not plist:
        return {"packs": 0, "index": 0, "full": 0, "on_demand": 0,
                "ratio_vs_full": 0.0, "ratio_vs_index": 0.0,
                "per_pack_budget": 0, "must_ratio": 0.0}
    idx = sum(index_cost(p, detail) for p in plist)
    full = sum(p.tokens for p in plist)
    must_total = sum(sum(f.tokens for f in p.required()) for p in plist)
    per_pack = max(0, budget - idx) // max(1, selected)
    on_demand = idx
    for p in plist[:selected]:
        must = sum(f.tokens for f in p.required())
        rest = p.tokens - must
        on_demand += must + min(rest, per_pack)
    return {
        "packs": len(plist),
        "index": idx,
        "full": full,
        "must_total": must_total,
        "on_demand": on_demand,
        "per_pack_budget": per_pack,
        "must_ratio": round(must_total / full, 3) if full else 0.0,
        "ratio_vs_full": round(on_demand / full, 3) if full else 0.0,
        "ratio_vs_index": round(on_demand / idx, 3) if idx else 0.0,
    }


def must_ratio(pack: Pack) -> float:
    """必须片段的体积占比。这个值直接决定懒装载的天花板。"""
    total = pack.tokens or 1
    return round(sum(f.tokens for f in pack.of_kind(KIND_MUST)) / total, 3)


def hot_packs(report: LoadReport, top: int = 10) -> List[Dict[str, object]]:
    """按实际消耗排序，找出「该优化谁」。"""
    agg: Dict[str, Dict[str, object]] = {}
    for e in report.events:
        slot = agg.setdefault(e.pack_id, {"pack": e.pack_id, "loads": 0,
                                          "tokens": 0, "dropped": 0})
        slot["loads"] = int(slot["loads"]) + 1               # type: ignore[arg-type]
        slot["tokens"] = int(slot["tokens"]) + e.tokens      # type: ignore[arg-type]
        slot["dropped"] = int(slot["dropped"]) + e.dropped_tokens  # type: ignore[arg-type]
    rows = sorted(agg.values(), key=lambda r: -int(r["tokens"]))  # type: ignore[arg-type]
    return rows[:top]
