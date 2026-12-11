"""编译缓存。

三条硬约束，违反任何一条都会让服务在生产上变得不可预测：

  1. **键必须包含仓库指纹**。只按 query 做键，别人推了个 commit 之后
     服务还在返回旧上下文——这类 bug 的现象是「改了 AGENTS.md 不生效」，
     排查方向会全部跑偏。
  2. **TTL 是兜底而不是主要依据**。文件 mtime 在容器里经常是镜像构建时间，
     不能当失效依据；指纹扫描（只读头部字节 + 目录结构）才是。
  3. **单飞（single-flight）**。同一 key 并发请求要合并成一次编译，
     否则冷启动时 20 个并发会同时扫 20 遍全盘。

LRU 的淘汰按「最久未使用」，但 always 保留最近用过的 N 条，
避免长尾 query 反复把热 key 挤出去。
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from ctxport.util import hashing


class CacheEntry:
    __slots__ = ("value", "created", "hits", "fingerprint", "compute_ms")

    def __init__(self, value: Any, fingerprint: str, compute_ms: int) -> None:
        self.value = value
        self.created = time.monotonic()
        self.hits = 0
        self.fingerprint = fingerprint
        self.compute_ms = compute_ms

    def age(self) -> float:
        return time.monotonic() - self.created

    def to_dict(self) -> Dict[str, Any]:
        return {"age_s": round(self.age(), 2), "hits": self.hits,
                "fingerprint": self.fingerprint,
                "compute_ms": self.compute_ms}


class CompileCache:
    def __init__(self, capacity: int = 64, ttl: float = 300.0,
                 pin: int = 8) -> None:
        self.capacity = max(1, capacity)
        self.ttl = max(1.0, ttl)
        self.pin = max(0, min(pin, self.capacity - 1))
        self._data: Dict[str, CacheEntry] = {}
        self._lock = threading.RLock()
        self._inflight: Dict[str, threading.Event] = {}
        self.stats = {"hit": 0, "miss": 0, "evict": 0, "coalesced": 0,
                      "expired": 0}

    # -- 键 ---------------------------------------------------------------

    @staticmethod
    def make_key(*parts: Any) -> str:
        return hashing.fold_short(*parts)

    # -- 读 ---------------------------------------------------------------

    def get(self, key: str, fingerprint: str = "") -> Optional[Any]:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                self.stats["miss"] += 1
                return None
            if entry.age() > self.ttl:
                del self._data[key]
                self.stats["expired"] += 1
                self.stats["miss"] += 1
                return None
            if fingerprint and entry.fingerprint != fingerprint:
                # 仓库变了，旧值作废
                del self._data[key]
                self.stats["miss"] += 1
                return None
            entry.hits += 1
            self.stats["hit"] += 1
            return entry.value

    def put(self, key: str, value: Any, fingerprint: str = "",
            compute_ms: int = 0) -> None:
        with self._lock:
            if key not in self._data and len(self._data) >= self.capacity:
                self._evict_one()
            self._data[key] = CacheEntry(value, fingerprint, compute_ms)

    def _evict_one(self) -> None:
        # 不淘汰最近 pin 条
        ordered = sorted(self._data.items(), key=lambda kv: kv[1].created)
        for key, _entry in ordered[:max(1, len(ordered) - self.pin)]:
            del self._data[key]
            self.stats["evict"] += 1
            return

    # -- 单飞 -------------------------------------------------------------

    def get_or_compute(self, key: str, fingerprint: str,
                       factory: Callable[[], Any]) -> Any:
        """并发安全的 get-or-compute。"""
        cached = self.get(key, fingerprint)
        if cached is not None:
            return cached

        with self._lock:
            ev = self._inflight.get(key)
            leader = ev is None
            if leader:
                ev = threading.Event()
                self._inflight[key] = ev
            else:
                self.stats["coalesced"] += 1

        if not leader:
            ev.wait(timeout=120)
            cached = self.get(key, fingerprint)
            return cached

        t0 = time.monotonic()
        try:
            value = factory()
            ms = int((time.monotonic() - t0) * 1000)
            self.put(key, value, fingerprint, ms)
            return value
        finally:
            with self._lock:
                self._inflight.pop(key, None)
            ev.set()

    # -- 维护 -------------------------------------------------------------

    def invalidate(self, key: str = "") -> int:
        with self._lock:
            if not key:
                n = len(self._data)
                self._data.clear()
                return n
            return 1 if self._data.pop(key, None) else 0

    def sweep(self) -> int:
        with self._lock:
            stale = [k for k, e in self._data.items() if e.age() > self.ttl]
            for k in stale:
                del self._data[k]
                self.stats["expired"] += 1
            return len(stale)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "size": len(self._data),
                "capacity": self.capacity,
                "ttl": self.ttl,
                "stats": dict(self.stats),
                "entries": {k: e.to_dict() for k, e in
                            sorted(self._data.items())},
            }


def workspace_fingerprint(root: str, max_files: int = 4000) -> str:
    """轻量指纹：只读 agent/skill 文件头 2KB + 目录结构。

    为什么不用完整内容哈希：仓库大时 I/O 会拖慢每次请求。
    头 2KB 足够覆盖 front-matter——那才是影响编译的部分。
    """
    from ctxport.discovery import scanner

    parts: List[str] = []
    try:
        res = scanner.scan(root, max_depth=8)
    except Exception:                          # noqa: BLE001
        return "scan-failed"

    targets = res.agents + res.skills + res.tools
    for f in targets[:max_files]:
        try:
            with open(f.abs, "rb") as fh:
                head = fh.read(2048)
        except OSError:
            head = b""
        parts.append("%s:%d:%s" % (f.rel, f.size,
                                   hashing.sha256_bytes(head)[:12]))
    return hashing.merkle(parts)


class CacheWarmer:
    """预热：把常见的 query 组合提前编译好。"""

    def __init__(self, cache: CompileCache,
                 builder: Callable[[str], Tuple[str, Any]]) -> None:
        self.cache = cache
        self.builder = builder

    def warm(self, queries: List[str]) -> Dict[str, Any]:
        warmed = 0
        failed = []
        for q in queries:
            try:
                key, value = self.builder(q)
                fingerprint = getattr(value, "workspace", None)
                fp = getattr(fingerprint, "fingerprint", "")
                self.cache.put(key, value, fp)
                warmed += 1
            except Exception as exc:            # noqa: BLE001
                failed.append({"query": q, "error": str(exc)})
        return {"warmed": warmed, "failed": failed}
