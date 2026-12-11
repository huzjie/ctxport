# -*- coding: utf-8 -*-
"""垃圾回收：只删「确定没人引用」的包。

CAS 的特点是永不覆盖，于是「改一次技能就多一个包的副本」。
一个活跃的仓库跑三个月，data/packs 能攒到几万个对象，其中绝大多数
是历史版本。回收是必须的，但**误删是不可接受的**（会静默返回旧内容，
比报错危险得多）。

所以这里的策略是「默认保守」：

    dry-run 是默认行为。不带 --apply 永远不删。

可达性从三处根出发：
    1. 当前工作区清单（manifest）里的全部 pack_id
    2. 显式钉住的地址（pins）
    3. 宽限期内的全部对象（按 mtime，默认 7 天）

第 3 条是保险丝：刚生成的包可能还没来得及写进清单就被判定为不可达。
只按可达性删，迟早会因为一个时序问题删掉正在用的东西。
"""

from __future__ import annotations

import os
import time
from typing import Dict, Iterable, List, Optional, Set

from . import integrity as ig
from .store import PackStore

DEFAULT_GRACE_DAYS = 7.0


class GcPlan:
    """一份回收计划。apply 之前全部只读。"""

    def __init__(self) -> None:
        self.keep: List[str] = []
        self.drop: List[str] = []
        self.keep_reason: Dict[str, str] = {}
        self.drop_reason: Dict[str, str] = {}
        self.bytes_reclaimable = 0

    @property
    def total(self) -> int:
        return len(self.keep) + len(self.drop)

    def summary(self) -> Dict[str, object]:
        return {
            "total": self.total,
            "keep": len(self.keep),
            "drop": len(self.drop),
            "reclaimable_kb": round(self.bytes_reclaimable / 1024.0, 1),
            "dropped_sample": self.drop[:20],
        }


def _mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def plan(store: PackStore, *,
         reachable_addrs: Iterable[str] = (),
         pin_addrs: Iterable[str] = (),
         grace_days: float = DEFAULT_GRACE_DAYS,
         now: Optional[float] = None) -> GcPlan:
    """算出该留什么、该删什么。不碰磁盘（除 stat）。"""
    reach = set(str(a) for a in reachable_addrs)
    pins = set(str(a) for a in pin_addrs)
    now_ts = time.time() if now is None else float(now)
    grace = max(0.0, float(grace_days)) * 86400.0

    p = GcPlan()
    for addr in store.addresses():
        path = store.path_for(addr)
        age = now_ts - _mtime(path)
        if addr in reach:
            p.keep.append(addr)
            p.keep_reason[addr] = "清单可达"
        elif addr in pins:
            p.keep.append(addr)
            p.keep_reason[addr] = "显式钉住"
        elif grace > 0 and age < grace:
            p.keep.append(addr)
            p.keep_reason[addr] = "宽限期内（%.1f 天）" % (age / 86400.0)
        else:
            p.drop.append(addr)
            p.drop_reason[addr] = "不可达且超过宽限期"
            try:
                p.bytes_reclaimable += os.path.getsize(path)
            except OSError:
                pass
    p.keep.sort()
    p.drop.sort()
    return p


def reachable_from_manifest(manifest_entries: Dict[str, Dict]) -> Set[str]:
    """从清单条目里抽可达地址。

    清单存的是「包指纹」，而 CAS 存的是「内容地址」。两者不同 ——
    指纹不含 meta，地址含。所以实际使用时由 `collect` 把两者对上，
    这里只做一个明确的边界：清单条目必须带 `addr` 字段才可达。
    """
    out: Set[str] = set()
    for _pid, entry in (manifest_entries or {}).items():
        addr = entry.get("addr")
        if addr:
            out.add(str(addr))
    return out


def collect(store: PackStore, gc_plan: GcPlan,
            apply: bool = False) -> Dict[str, object]:
    """执行回收。默认 dry-run。"""
    deleted: List[str] = []
    failed: List[str] = []
    if apply:
        for addr in gc_plan.drop:
            try:
                if store.delete(addr):
                    deleted.append(addr)
            except OSError:
                failed.append(addr)
    return {
        "applied": bool(apply),
        "planned": len(gc_plan.drop),
        "deleted": len(deleted),
        "failed": failed,
        "kept": len(gc_plan.keep),
        "reclaimable_kb": round(gc_plan.bytes_reclaimable / 1024.0, 1),
    }


def prune_duplicates(store: PackStore) -> Dict[str, object]:
    """找出「内容完全相同但地址不同」的对象。

    正常情况下不应该有 —— 地址就是内容哈希。出现即意味着有人手动
    改过存储，或者压缩开关不一致导致信封不同但内容相同。
    清楚报出来，交给人工判断，不自动删。
    """
    by_content: Dict[str, List[str]] = {}
    for addr in store.addresses():
        try:
            raw = store.get_bytes(addr, verify=False)
        except Exception:                      # noqa: BLE001
            continue
        by_content.setdefault(ig.address(raw), []).append(addr)
    dupes = {k: sorted(v) for k, v in by_content.items() if len(v) > 1}
    return {"duplicates": dupes, "count": len(dupes)}


def compact_hints(store: PackStore) -> Dict[str, object]:
    """清理孤儿 .hint 文件（对应包已被删掉）。"""
    removed = 0
    if not os.path.isdir(store.root):
        return {"removed": 0}
    for dirpath, _d, files in os.walk(store.root):
        for name in files:
            if not name.endswith(".hint"):
                continue
            main = os.path.join(dirpath, name[:-5])
            if not os.path.isfile(main):
                try:
                    os.unlink(os.path.join(dirpath, name))
                    removed += 1
                except OSError:
                    pass
    return {"removed": removed}
