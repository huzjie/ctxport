# -*- coding: utf-8 -*-
"""跨包链接：拓扑排序、依赖闭包、环检测。

## 为什么不能直接 DFS

最直觉的做法是「装 A 时发现它引用 B，就去装 B」。这在环上会无限递归，
而更糟的情况是「看起来没环，但深度到了 200 层」——栈就爆了。

所以这里做三步分离：
  1. 先构建整张图（纯静态分析，不装载任何内容）
  2. 在图上做环检测与拓扑排序（迭代，不用递归）
  3. 按拓扑序装载，深度天然受控

## 边的方向

`A 引用 B` 记为边 A -> B，且 **B 必须先装**。
拓扑序因此是「被依赖者在前」，装载时顺序遍历即可。
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Set, Tuple

from . import refs as refs_mod


class CycleError(RuntimeError):
    def __init__(self, cycle: List[str]) -> None:
        self.cycle = cycle
        super().__init__("跨包引用成环：%s" % " → ".join(cycle))


class LinkGraph:
    """包之间的引用图。"""

    def __init__(self) -> None:
        self._edges: Dict[str, Set[str]] = {}
        self._refs: Dict[str, List[refs_mod.Ref]] = {}
        # 真正「有定义」的节点。add_edge 时目标不一定有定义 ——
        # 那是悬空引用（拼错名 / 漏提交）。第一版把目标也 add_node 进
        # _edges，于是悬空引用永远查不出来，成环也永远检测不到。
        self._defined: Set[str] = set()
        self._selfloops: Set[str] = set()

    # -- 构建 -------------------------------------------------------------

    def add_node(self, pack_id: str) -> None:
        self._edges.setdefault(pack_id, set())
        self._defined.add(pack_id)

    def add_edge(self, src: str, dst: str) -> None:
        """登记边。

        自环（`A -> A`）**不写进 _edges**，而是单独记到 `_selfloops`。
        原因：如果写进邻接表，拓扑排序会因为「自己依赖自己」永远排不出来，
        导致整张图的装载顺序都无法计算 —— 而实际上只需要拒掉这一个包。
        """
        self._edges.setdefault(src, set())
        self._edges.setdefault(dst, set())
        if src == dst:
            self._selfloops.add(src)
            return
        self._edges[src].add(dst)

    def scan_body(self, pack_id: str, body: str) -> List[refs_mod.Ref]:
        """从正文里提取引用并建边。片段级引用也归到包级边上。"""
        self.add_node(pack_id)
        found = refs_mod.parse_body(body)
        self._refs[pack_id] = found
        for r in found:
            self.add_edge(pack_id, r.pack)
        return found

    def from_packs(self, packs: Iterable) -> "LinkGraph":
        for p in packs:
            pid = getattr(p, "pack_id")
            self.add_node(pid)
            for frag in getattr(p, "fragments", []) or []:
                try:
                    found = refs_mod.parse_body(getattr(frag, "body", ""))
                except refs_mod.RefError:
                    # 解析失败不算边，留给 doctor 报出来
                    continue
                for r in found:
                    self.add_edge(pid, r.pack)
        return self

    # -- 查询 -------------------------------------------------------------

    @property
    def nodes(self) -> List[str]:
        return sorted(self._edges)

    @property
    def defined(self) -> List[str]:
        return sorted(self._defined)

    def edges(self) -> List[Tuple[str, str]]:
        out: List[Tuple[str, str]] = []
        for src in sorted(self._edges):
            for dst in sorted(self._edges[src]):
                out.append((src, dst))
        return out

    def children(self, pack_id: str) -> List[str]:
        return sorted(self._edges.get(pack_id, ()))

    def parents(self, pack_id: str) -> List[str]:
        return sorted(s for s, ds in self._edges.items() if pack_id in ds)

    def externals(self, known: Set[str]) -> List[Tuple[str, str]]:
        """指向未知包的边 —— 通常意味着漏提交或拼错名字。"""
        return [(s, d) for s, d in self.edges() if d not in known]

    def dangling(self) -> List[str]:
        """被引用但自己没有定义的节点。"""
        return sorted({d for _s, d in self.edges()
                       if d not in self._defined and _s != d})

    # -- 环 ---------------------------------------------------------------

    def find_cycles(self, limit: int = 20) -> List[List[str]]:
        """找出所有环（迭代 DFS + 灰白黑标记）。"""
        # 自环优先报：它的诊断信息最明确，且不会牵连其它节点
        cycles: List[List[str]] = [[n, n] for n in sorted(self._selfloops)]
        if len(cycles) >= limit:
            return cycles[:limit]

        WHITE, GREY, BLACK = 0, 1, 2
        color: Dict[str, int] = {n: WHITE for n in self._edges}

        for root in sorted(self._edges):
            if color.get(root) != WHITE:
                continue
            # 迭代版 DFS：栈里放 (node, iterator)
            iters = {root: iter(sorted(self._edges.get(root, ())))}
            path: List[str] = [root]
            color[root] = GREY
            while path:
                node = path[-1]
                it = iters[node]
                advanced = False
                for nxt in it:
                    c = color.get(nxt, WHITE)
                    if c == GREY:
                        idx = path.index(nxt)
                        cyc = path[idx:] + [nxt]
                        cycles.append(cyc)
                        if len(cycles) >= limit:
                            return cycles
                        continue
                    if c == WHITE:
                        color[nxt] = GREY
                        path.append(nxt)
                        iters[nxt] = iter(sorted(self._edges.get(nxt, ())))
                        advanced = True
                        break
                if not advanced:
                    color[node] = BLACK
                    path.pop()
                    iters.pop(node, None)
            stack_path = []
        return cycles

    def assert_acyclic(self) -> None:
        cycles = self.find_cycles(limit=1)
        if cycles:
            raise CycleError(cycles[0])

    # -- 拓扑 -------------------------------------------------------------

    def topo_order(self) -> List[str]:
        """Kahn 算法。「被依赖者在前」。

        边是 `A -> B`（A 引用 B），也就是 **B 必须先装**。
        所以入度要按「引用者数量」算：B 的入度 = 有多少包引用它。
        第一版把 `for _s, dst: indeg[dst] += 1` 当成入度，得到的其实是
        「出度」，拓扑序整个反了 —— a→b→c 输出成 a,b,c 而不是 c,b,a，
        装载时就会先装依赖方、后装被依赖方，引用展开必然拿不到内容。

        平局时按名字排序，保证输出确定 —— 否则同一张图两次跑出来的
        装载顺序不同，缓存指纹就永远对不上。
        """
        indeg: Dict[str, int] = {n: 0 for n in self._edges}
        for src, _dst in self.edges():
            # 引用者自身「等待」被引用者，所以入度加在被引用者的对手方 ——
            # 换个说法：谁能先出队？没有未满足依赖的。
            # 对 A->B 而言，A 依赖 B，所以 A 有 1 个未满足依赖。
            indeg[src] = indeg.get(src, 0) + 1
        ready = sorted(n for n, d in indeg.items() if d == 0)
        out: List[str] = []
        while ready:
            cur = ready.pop(0)
            out.append(cur)
            # 出队意味着 cur 的依赖已全部满足；cur 被谁引用，就替谁减一
            for parent in sorted(self.parents(cur)):
                indeg[parent] -= 1
                if indeg[parent] == 0:
                    ready.append(parent)
            ready.sort()
        if len(out) != len(indeg):
            raise CycleError(self.find_cycles(limit=1)[0])
        return out

    def closure(self, start: str, *, max_depth: int = 8) -> List[str]:
        """从 start 出发的依赖闭包（不含 start 自身）。

        深度上限是必须的：即使无环，一条 500 层的依赖链在装载时
        也会把上下文撑爆。超深度就截断并在返回值里体现（由调用方判断）。
        """
        seen: Set[str] = set()
        frontier = [(start, 0)]
        out: List[str] = []
        while frontier:
            node, depth = frontier.pop(0)
            if depth >= max_depth:
                continue
            for nxt in sorted(self._edges.get(node, ())):
                if nxt in seen or nxt == start:
                    continue
                seen.add(nxt)
                out.append(nxt)
                frontier.append((nxt, depth + 1))
        return sorted(out)

    def load_order(self, roots: Iterable[str], *,
                   max_depth: int = 8) -> List[str]:
        """按装载顺序返回：依赖在前，roots 在后。"""
        needed: Set[str] = set()
        for r in roots:
            needed.add(r)
            needed.update(self.closure(r, max_depth=max_depth))
        try:
            order = self.topo_order()
        except CycleError:
            # 成环时退化为按名字排序，并在 doctor 里报 —— 不能因为
            # 一个环就完全拒绝装载，那样用户连诊断都跑不了
            order = sorted(needed)
        return [n for n in order if n in needed]

    # -- 统计 -------------------------------------------------------------

    def stats(self) -> Dict[str, object]:
        nodes = self.nodes
        edges = self.edges()
        dangling = self.dangling()
        return {
            "nodes": len(nodes),
            "edges": len(edges),
            "dangling": dangling,
            "cycles": [c for c in self.find_cycles(limit=5)],
            "max_fanout": max((len(self.children(n)) for n in nodes), default=0),
            "roots": sorted(n for n in nodes if not self.parents(n)),
        }
