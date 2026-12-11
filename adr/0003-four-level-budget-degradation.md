# ADR-0003：四级预算水位 full → trim → outline → head

- 状态：已接受
- 日期：2026-12-11
- 决策者：核心维护组

## 背景

上下文是有硬上限的。超了怎么办？业界常见做法是三种，都不好：

1. **报错退出** —— 用户体验极差，而且用户并不知道该删哪一段。
2. **从头截断** —— 最蠢。技能正文最有价值的部分往往在中后段（具体步骤），
   砍掉尾部只留开头那句"本技能用于部署"毫无意义。
3. **让用户自己调预算** —— 把问题推回给用户，等于没做。

真正需要的是：**在给定预算内，自动找到"信息损失最小"的呈现方式。**

## 决策

为每个上下文单元定义**四级保真度水位**，逐级降级，直到装进预算：

| 水位 | 内容 | 典型压缩比 | 保留什么 |
| --- | --- | --- | --- |
| `full` | 原文全量 | 1.0 | 一切 |
| `trim` | 删掉标记为 `flex` 的段落 | 0.4~0.7 | 骨架 + 关键步骤 |
| `outline` | 只留标题行（`#`/`##`/`###`）+ 每段首行 | 0.1~0.2 | 结构，能看出"这里讲了什么" |
| `head` | description + 首段正文，硬兜底 200 字符 | 0.02~0.05 | 一句话说明 |

段落划分由 `budget/allocator.py:split_sections` 完成，规则：

- 按 `#` 标题切段，**代码围栏内（```` ``` ````）的 `#` 不算标题**
- 第一个标题之前的散文归入 `level=0` 的虚拟段（很多 SKILL.md 开头就是一段说明）
- 每个段带 `flex` 标记：显式写了 `<!-- flex -->` 或属于"示例/参考/附录"章节

降级策略由 `budget.strategy` 控制：

```yaml
budget:
  strategy: shrink-flex    # fail | shrink-flex | shrink-all
  min_shrink_lines: 3      # 短于 3 行的段不压，压了也省不了
```

- `fail` — 装不下就 `BudgetImpossible`，退出码 4。适合"预算绝不能超"的硬约束场景。
- `shrink-flex` — 只压 flex 段，保留全部核心段。**默认值**。
- `shrink-all` — 所有段都可压，最激进。

## 关键实现细节：单调性

降级过程必须**单调**：`outline` 的结果绝不能比 `trim` 更长。

这个坑真实踩过。第一版 `outline` 只保留标题行，但把段内所有正文删掉后，
原本被 `trim` 删掉的 flex 段标题**被重新加回来**了——删正文反而变长。

修复：

```python
def outline(section, ...):
    # 1. 遍历时包含 flex 段（否则标题丢失、结构信息不一致）
    # 2. 过滤空行和围栏行
    # 3. 每段只留第一行
    candidate = ...
    # 4. 结果必须严格短于 trim，否则退回 trim
    if len(candidate) >= len(trimmed):
        return trimmed
    return candidate
```

第四条是"单调性守卫"。任何降级实现都应该有这样一个守卫，
否则优化反而会退化成劣化。

## 两级降级循环

`allocate()` 做两轮：

**第一轮（逐单元降级）** — 从 `full` 开始，对每个单元逐级调用 `_step_down`：

```python
for item in items:
    while item.tokens > allocate(item) and item.level > LEVEL_HEAD:
        new = _step_down(item)
        if new.tokens >= item.tokens:
            # 压不动了，回滚并停止压这个单元
            break
        item = new
```

**第二轮（全局兜底）** — 若还有剩余超支，按 `_shrink_order`（先 flex 段多的、
后 always_apply 的）继续压，直到装下或抛 `BudgetImpossible`。

`_step_down` 里 `if new.tokens >= item.tokens: break` 这个判断同样单调性守卫——
在 `min_shrink_lines` 很大或段很短时，压一级可能一点都没省，此时继续压只会浪费时间。

## 拒绝的替代方案

**按 token 切片（char/4 硬截）** —— 简单，但会把句子、代码块切半，
模型看到 `def deploy(` 后面没了，产生幻觉补全。

**LLM 自己总结压缩** —— 效果好但要在编译期调模型，违反"离线可复现"（ADR-0004），
且每次编译结果不同。

**重要性打分（用模型打）** —— 同上。

我们选择"无损的结构化削减"：先删可删的（flex），再抽象（outline），最后兜底（head）。
整个过程零模型调用、完全确定。

## 后果

**好处**

- 永远不会因超预算而失败（除非 `strategy: fail` 或连 `head` 都装不下）。
- 信息损失最小化且**可解释**：`ctxport budget` 会打印每个单元降了几级、为什么。

**代价**

- `flex` 标记需要人来打。好在有默认规则（示例/参考/附录章节自动 flex），
  绝大多数情况不用手写。
- outline 的"每段首行"在散文化段落里可能截断在半句。可以接受——它的作用是
  让模型知道"这里有这块内容，需要就去看全文"。

## 验证

`tests/test_budget.py` 20 个用例，重点：
- `test_outline_never_longer_than_trim` — 单调性
- `test_head_has_fallback` — 短到无描述时仍能给出内容
- `test_impossible_raises` — 5 单元 / 200 总预算 / 100 可用 时正确抛错
- `test_single_item_can_compress_to_head` — 单单元能压到底
