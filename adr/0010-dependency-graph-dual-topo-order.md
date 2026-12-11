# ADR-0010：依赖图三色环检测 + 双拓扑序

- 状态：已接受
- 日期：2026-12-11
- 决策者：核心维护组

## 背景

技能之间会相互依赖：

```yaml
# skills/migrate-db/SKILL.md
---
name: migrate-db
dependencies: [backup-db, check-conn]
---
```

依赖有两个用途，且方向相反：

1. **装载**：要装载 `migrate-db`，必须先装载 `backup-db` 和 `check-conn`（它们的
   正文要先出现，模型才能理解迁移的前置步骤）。这是**依赖在前**。
2. **呈现**：给模型看的时候，先看总览（`migrate-db` 是要干什么），再看细节。
   这是**根在前**。

同一个图，两种序。而且必须先检测环：`a → b → a` 的情况下任何拓扑序都不存在。

## 决策

**三色迭代 DFS 检测环 + 双拓扑序（依赖在前 / 根在前）。**

### 三色 DFS 检测环

```python
WHITE, GRAY, BLACK = 0, 1, 2

def detect_cycle(graph):
    color = {n: WHITE for n in graph.nodes}
    stack = []          # 当前路径
    found = []

    for start in sorted(graph.nodes):
        if color[start] != WHITE:
            continue
        # 显式栈，避免递归深度限制
        work = [(start, iter(sorted(graph.deps_of(start))))]
        color[start] = GRAY
        stack.append(start)
        while work:
            node, it = work[-1]
            for nxt in it:
                if color[nxt] == WHITE:
                    color[nxt] = GRAY
                    stack.append(nxt)
                    work.append((nxt, iter(sorted(graph.deps_of(nxt)))))
                    break
                if color[nxt] == GRAY:
                    # 找到环：stack 里从 nxt 到当前就是环
                    i = stack.index(nxt)
                    found.append(list(stack[i:]) + [nxt])
            else:
                # 邻居走完
                work.pop()
                color[node] = BLACK
                stack.pop()

    return found
```

为什么用三色而不是简单 visited 集合？

简单 visited 只能说"访问过"，分不清"在栈上"（GRAY，还在当前递归路径里）和
"已完成"（BLACK，所有后代都处理完了）。只有 GRAY 才意味着环。

为什么用显式栈而不是递归？

Python 默认递归深度 1000。真有 1000+ 技能的长链会爆栈。显式栈没有这个限制。

`for...else` 的用法：`else` 在循环**没被 break** 时执行——也就是"邻居全看完了"，
此时可以出栈。这个写法让状态机逻辑紧凑，但可读性有代价，注释必须写清楚。

### 双拓扑序

**`topo_order()` —— 依赖在前（用于装载）**

在**反向图**上做 Kahn 算法：

```python
def topo_order(graph):
    # 反向图：dep -> [dependents]
    indeg = {n: len(graph.deps_of(n)) for n in graph.nodes}
    reverse = graph.reverse()
    queue = sorted(n for n in graph.nodes if indeg[n] == 0)
    out = []
    while queue:
        n = queue.pop(0)
        out.append(n)
        for m in sorted(reverse.deps_of(n)):
            indeg[m] -= 1
            if indeg[m] == 0:
                queue.append(m)
        queue.sort()          # 保证确定性（ADR-0004）
    return out
```

这个坑踩过。第一版直接在原图上做 Kahn，得到的是 `['a', 'b', 'c']`，
而测试期望 `['c', 'b', 'a']`——因为原图上"入度为 0"的是**根**（没人依赖它），
先输出根，而我们要先输出依赖。所以必须在反向图上做。

**`build_order()` —— 根在前（用于呈现）**

DFS 后序取反：

```python
def build_order(graph, roots):
    seen = set()
    out = []
    def visit(n):
        if n in seen: return
        seen.add(n)
        for d in sorted(graph.deps_of(n)):
            visit(d)
        out.append(n)       # 后序
    for r in sorted(roots):
        visit(r)
    out.reverse()           # 反序 => 根在前
    return out
```

`build_order` 的语义是"从这些根出发，按呈现顺序给出闭包内的所有节点"：
根自己在前，然后递归它的依赖。

### 限深闭包

`closure(roots, max_depth=None)` 做 BFS 展开依赖：

```python
def closure(self, roots, max_depth=None):
    seen = set(roots)
    out = list(roots)
    frontier = list(roots)
    depth = 0
    while frontier:
        if max_depth is not None and depth >= max_depth:
            break
        nxt = []
        for n in frontier:
            for d in sorted(self.deps_of(n)):
                if d not in seen:
                    seen.add(d)
                    out.append(d)
                    nxt.append(d)
        frontier = nxt
        depth += 1
    return out
```

`max_depth` 防止一个 `always_apply` 技能意外拉进整张图。

### 强连通分量（Tarjan）

`strongly_connected()` 给环检测一个**更好的人读输出**：环不是一个列表，
而是一组互相可达的节点。Tarjan 一次遍历出所有 SCC，`len(scc) > 1` 的就是环。

用于 `ctxport check` 的报错信息：

```
[FAIL] 依赖环: migrate-db → check-conn → migrate-db
       修复建议：把 check-conn 对 migrate-db 的依赖改成 depends_on 之外的声明，
       或拆出公共前置技能。
```

比 "cycle detected" 有用得多。

## 拒绝的替代方案

**只做环检测不排序** —— 装载顺序不确定，模型看到 `migrate-db` 却不知道
`backup-db`，会自己发明备份步骤。

**单一拓扑序** —— 满足不了"装载要依赖在前、呈现要根在前"的双向需求。

**递归 DFS** —— 深度限制。

**忽略环（遇环就截断）** —— 静默降级，违反"子集必须响"（ADR-0001 同源原则）。

## 后果

**好处**

- 装载顺序正确，模型看到的是"先前置、后主任务"的合理叙事。
- 环检测精确到具体环路，报错可操作。
- 无递归深度限制。

**代价**

- 两套排序逻辑要分别维护、分别测试。`explain_order` 命令同时展示两种，
  方便调试。
- 每次 `queue.sort()` 有 O(n log n) 开销。技能数 <200 时可忽略。

## 验证

`tests/test_index.py`：
- `test_detect_cycle_two_nodes` / `test_detect_cycle_three_nodes`
- `test_topo_order_deps_first` — `['a','b','c']` 依赖链返回 `['c','b','a']`
- `test_build_order_roots_first` — 根在列表头
- `test_closure_depth_limit` — 限深正确
- `test_tarjan_scc` — SCC 集合正确
- `test_topo_order_stable` — 重复调用结果一致
