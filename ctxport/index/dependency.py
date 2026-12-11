"""依赖图与拓扑排序。

为什么不能用 DFS 递归做环检测：
  上下文装载受 `dependency_depth` 限制，递归的「深度」和「允许的依赖层数」
  是两个概念。混在一起的后果是：depth=2 时，A->B->C->A 这种环
  在 C 处就停了，环永远测不出来，结果每次装载顺序都不同。

所以这里做两件事分开：
  1. `detect_cycle`：在完整图上做三色标记，找真实环（不受深度限制）
  2. `closure`：在限深图上做 BFS，得到要装的集合
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Set, Tuple

from ctxport.errors import CycleDetected, MissingDependency


class Graph:
    """有向图，节点是 skill id。"""

    def __init__(self) -> None:
        self._edges: Dict[str, List[str]] = {}
        self._nodes: Set[str] = set()

    def add_node(self, node: str) -> None:
        self._nodes.add(node)
        self._edges.setdefault(node, [])

    def add_edge(self, src: str, dst: str) -> None:
        """src 依赖 dst。"""
        self.add_node(src)
        self.add_node(dst)
        if dst not in self._edges[src]:
            self._edges[src].append(dst)

    @property
    def nodes(self) -> List[str]:
        return sorted(self._nodes)

    def edges(self, node: str) -> List[str]:
        return sorted(self._edges.get(node, []))

    def reverse(self) -> "Graph":
        g = Graph()
        for n in self._nodes:
            g.add_node(n)
        for src, dsts in self._edges.items():
            for dst in dsts:
                g.add_edge(dst, src)
        return g

    def to_dict(self) -> Dict[str, List[str]]:
        return {n: self.edges(n) for n in self.nodes}

    def __len__(self) -> int:
        return len(self._nodes)


def build(deps: Dict[str, Iterable[str]],
          known: Optional[Iterable[str]] = None,
          allow_external: bool = True) -> Graph:
    """从 id -> [依赖] 的映射构建图。"""
    g = Graph()
    universe = set(known or deps.keys())
    for n in universe:
        g.add_node(n)
    for src, dsts in deps.items():
        g.add_node(src)
        for dst in dsts:
            g.add_edge(src, str(dst))

    if not allow_external:
        missing = {(s, d) for s, ds in deps.items() for d in ds
                   if d not in universe}
        if missing:
            first = sorted(missing)[0]
            raise MissingDependency(
                "%s 依赖了不存在的 %s（共 %d 处）"
                % (first[0], first[1], len(missing)), pairs=sorted(missing))
    return g


def missing_dependencies(g: Graph, known: Iterable[str]) -> List[Tuple[str, str]]:
    universe = set(known)
    out = []
    for src in g.nodes:
        for dst in g.edges(src):
            if dst not in universe:
                out.append((src, dst))
    return sorted(out)


def detect_cycle(g: Graph, limit: int = 5000) -> Optional[List[str]]:
    """三色标记，返回第一个找到的环（含首尾重复），无环返回 None。"""
    WHITE, GRAY, BLACK = 0, 1, 2
    color: Dict[str, int] = {n: WHITE for n in g.nodes}
    stack: List[Tuple[str, int]] = []
    steps = 0

    for start in g.nodes:
        if color[start] != WHITE:
            continue
        stack.append((start, 0))
        color[start] = GRAY
        while stack:
            steps += 1
            if steps > limit:
                return None
            node, idx = stack[-1]
            children = g.edges(node)
            if idx < len(children):
                stack[-1] = (node, idx + 1)
                child = children[idx]
                if color.get(child, WHITE) == GRAY:
                    # 回溯出环
                    path = [n for n, _ in stack]
                    try:
                        pos = path.index(child)
                    except ValueError:
                        pos = 0
                    return path[pos:] + [child]
                if color.get(child, WHITE) == WHITE:
                    color[child] = GRAY
                    stack.append((child, 0))
            else:
                color[node] = BLACK
                stack.pop()
    return None


def require_acyclic(g: Graph) -> None:
    cyc = detect_cycle(g)
    if cyc:
        raise CycleDetected(cyc)


def topo_order(g: Graph) -> List[str]:
    """Kahn 拓扑序，**依赖在前**。有环抛异常。

    注意方向：`add_edge(src, dst)` 的语义是「src 依赖 dst」，
    所以 dst 必须先出队。用「按入度 0 出队」会把 src 先输出——
    那个方向是「被依赖者在前」，正好反过来。
    正确做法是在**反向图**上做 Kahn（把依赖边翻过来）。
    """
    rg = g.reverse()
    indeg: Dict[str, int] = {n: 0 for n in rg.nodes}
    for src in rg.nodes:
        for dst in rg.edges(src):
            indeg[dst] = indeg.get(dst, 0) + 1

    ready = sorted(n for n, d in indeg.items() if d == 0)
    out: List[str] = []
    while ready:
        node = ready.pop(0)
        out.append(node)
        for dst in rg.edges(node):
            indeg[dst] -= 1
            if indeg[dst] == 0:
                ready.append(dst)
                ready.sort()

    if len(out) != len(rg.nodes):
        cyc = detect_cycle(g)
        raise CycleDetected(cyc or ["<unknown>"])
    return out


def build_order(g: Graph, roots: Iterable[str]) -> List[str]:
    """装载顺序：依赖 dfs 后序，根在前。

    为什么不用 topo_order：Kahn 会把「没有依赖的节点」全部排在前面，
    于是 `deploy` 的依赖 `test-run` 可能出现在 `unrelated-tool` 之后。
    对「按顺序装载」的语义来说，正确的顺序是「先根、根内部先递归依赖」。
    """
    seen: Dict[str, int] = {}
    out: List[str] = []

    def visit(node: str, stack: List[str]) -> None:
        state = seen.get(node, 0)
        if state == 2:
            return
        if state == 1:
            raise CycleDetected(stack[stack.index(node):] + [node])
        seen[node] = 1
        stack.append(node)
        for dep in g.edges(node):
            visit(dep, stack)
        stack.pop()
        seen[node] = 2
        out.append(node)

    for r in roots:
        visit(r, [])
    return out


def closure(g: Graph, roots: Iterable[str], depth: int = 2) -> Dict[str, int]:
    """从 roots 出发的限深闭包，返回 node -> 距根最短层数。

    depth=0 表示只装根本身。
    """
    levels: Dict[str, int] = {}
    frontier: List[str] = []
    for r in roots:
        if r not in levels:
            levels[r] = 0
            frontier.append(r)

    for level in range(1, depth + 1):
        nxt: List[str] = []
        for node in sorted(frontier):
            for dep in g.edges(node):
                if dep not in levels:
                    levels[dep] = level
                    nxt.append(dep)
        frontier = nxt
        if not frontier:
            break
    return levels


def reverse_closure(g: Graph, targets: Iterable[str],
                    depth: int = 3) -> Dict[str, int]:
    """反向闭包：谁依赖了 targets。用于「改了 A 要连带装哪些」。"""
    return closure(g.reverse(), targets, depth)


def strongly_connected(g: Graph) -> List[List[str]]:
    """Tarjan 强连通分量。长度 > 1 的分量就是环的集合。

    比 detect_cycle 贵，但能一次给出所有环，用于 `ctxport check` 报告。
    """
    index_counter = [0]
    stack: List[str] = []
    lowlink: Dict[str, int] = {}
    index: Dict[str, int] = {}
    on_stack: Dict[str, bool] = {}
    result: List[List[str]] = []

    def strongconnect(v: str) -> None:      # 迭代版更稳，但这里图很小
        index[v] = index_counter[0]
        lowlink[v] = index_counter[0]
        index_counter[0] += 1
        stack.append(v)
        on_stack[v] = True
        for w in g.edges(v):
            if w not in index:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif on_stack.get(w):
                lowlink[v] = min(lowlink[v], index[w])
        if lowlink[v] == index[v]:
            comp: List[str] = []
            while True:
                w = stack.pop()
                on_stack[w] = False
                comp.append(w)
                if w == v:
                    break
            result.append(sorted(comp))

    for node in g.nodes:
        if node not in index:
            strongconnect(node)
    return [c for c in result if len(c) > 1]


def ancestors_map(g: Graph) -> Dict[str, List[str]]:
    """每个节点直接依赖谁（给报告用）。"""
    return {n: g.edges(n) for n in g.nodes}


def explain_order(g: Graph, node: str, depth: int = 4) -> List[str]:
    """给「为什么这个 skill 被装上」生成一条可读的路径。"""
    r = g.reverse()
    levels = closure(r, [node], depth)
    out = []
    for n, lv in sorted(levels.items(), key=lambda kv: kv[1]):
        out.append("%s%s" % ("  " * lv, n))
    return out
