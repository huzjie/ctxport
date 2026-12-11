# ADR-0017：图里「被引用」不等于「已定义」

- 状态：已接受
- 日期：2026-12-11
- 决策者：核心维护组

## 背景

跨包引用图用来算拓扑序、查悬空引用、检环。第一版的建图接口长这样：

```python
def add_edge(self, src, dst):
    self.add_node(src)
    self.add_node(dst)      # ← 问题在这一行
    if src != dst:
        self._edges[src].add(dst)
```

`add_node` 同时把节点塞进 `_edges`（邻接表），于是 `dst` 一出现
就被当成"已定义的节点"。

后果有两个，都不报错，只是**永远查不出来**：

1. **悬空引用检测失效**。`dangling()` 的实现是
   `{d for _s, d in edges if d not in self._edges}` —— 而 `dst` 刚才
   已经被加进 `_edges` 了，集合恒为空。所以拼错的包名、漏提交的包，
   全都表现为"一切正常"。
2. **环检测失效**。自环 `A -> A` 因为 `if src != dst` 直接被跳过，
   `A → B → A` 这种还能查出来，但自环永远漏。

实测：`examples/03_cross_ref.py` 里 `postmortem` 是故意写的悬空引用，
`dangling()` 返回 `[]`。

## 决策

把"节点存在"和"节点有定义"拆成两个集合。

```python
self._edges: Dict[str, Set[str]] = {}   # 邻接表（可以有悬空目标）
self._defined: Set[str] = set()         # 真正有定义的包
self._selfloops: Set[str] = set()       # 自环单独记
```

- `add_node(pid)` → 同时进 `_edges` 和 `_defined`（由 `from_packs` 调用）
- `add_edge(src, dst)` → 只进 `_edges`，**不动 `_defined`**
- `src == dst` → 记到 `_selfloops`，不写邻接表

`dangling()` 改成对 `_defined` 判断：

```python
return sorted({d for _s, d in self.edges()
               if d not in self._defined and _s != d})
```

## 关键细节：拓扑序的入度方向

顺带修了另一个同源缺陷。原实现：

```python
for _s, dst in self.edges():
    indeg[dst] += 1          # ← 这算的是出度
```

边是 `A -> B`（A 引用 B），语义是 **B 必须先装**。
所以 `A` 才有未满足依赖，入度应该加在 `A` 上：

```python
for src, _dst in self.edges():
    indeg[src] += 1
...
# 出队后，替所有「引用当前节点」的父节点减一
for parent in self.parents(cur):
    indeg[parent] -= 1
```

原实现下 `a→b→c` 输出成 `a,b,c` 而不是 `c,b,a`，
装载时先装依赖方、后装被依赖方，引用展开必然拿不到内容。
测试 `test_topo_dependency_first` 抓到了这个问题。

## 关键细节：自环不能进邻接表

自环如果写进 `_edges`，拓扑排序会因"自己依赖自己"永远排不出来，
整个图的装载顺序都算不出来。而实际只需要拒掉这一个包。

所以自环单独收集，`find_cycles()` 优先返回：

```python
cycles = [[n, n] for n in sorted(self._selfloops)]
```

自环的诊断信息最明确（不用猜链条），先报它体验最好。

## 后果

**好处**

- 悬空引用、自环、真环都能检出，且各自诊断信息互不污染。
- 拓扑序语义正确：被依赖者在前。
- `stats()` 里的 `roots`（无父节点）也因此变准 —— 它现在真的是"入口包"。

**代价**

- 调用方不能再"顺手"加边就完事，必须先 `add_node` 声明定义。
  这是**有意的**：把"声明存在"变成一个显式动作，正好能暴露
  "我引用了但没提供"的问题。

## 验证

`tests/test_pack_loader.py::TestLinker`：
- `test_dangling` — 悬空引用必须检出
- `test_self_loop_ignored_as_edge` — 自环不进边集
- `test_topo_dependency_first` — 拓扑序方向
- `test_assert_acyclic_raises` — 自环也拦
- `test_closure_depth_limit` — 深度上限
