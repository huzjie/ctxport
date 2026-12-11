# ADR-0014：降级阶梯必须「少给细节」，不能「整段消失」

- 状态：已接受
- 日期：2026-12-11
- 决策者：核心维护组

## 背景

ADR-0003 定义了四级保真度水位（full → trim → outline → head），
那是**层内**的降级。引入上下文包之后出现了新的问题：
**包内**片段装不下时，该走哪条路？

第一版的做法很自然：

```python
keep, drop = token_budget_split(pack, budget)   # 按预算切两堆
for f in drop:
    result.dropped.append(f.fid)                # 丢掉的记录下来
```

实测结果：

```
budget 200 -> 41 tokens  ['full','full','full']    # 正常
budget  20 -> 25 tokens  ['full','full']           # 只剩 must
```

预算 20 时，`注意` 这一节（16 token）被整段丢掉。但它的内容其实是
**「回滚必须先确认上一个 revision 可用」** —— 一条关键约束。

这不是降级，这是功能失效。而且更隐蔽：装载结果看起来"正常"，只是少了一节。

## 决策

**降级 = 少给细节；丢弃 = 最后手段。** 三档阶梯，逐档尝试：

| 档 | 模式 | 内容 | 成本 |
| --- | --- | --- | --- |
| 1 | `full` | 原文 | 全额 |
| 2 | `head` | 首句 / 标题结构 | 压到目标额度 |
| 3 | `index` | 一行坐标 `- （xx 未装载）` | 约 2 token |
| 4 | 丢弃 | 完全不给 | 0 |

每一档都必须**实际检查装得下**再采用，检查不过才下探。

## 关键实现细节一：短正文不能"不降级"

第一版 `_heads()` 有这条规则：

```python
if tokencount.estimate(src) <= 12 or len(src) <= 60:
    return src          # 够短就原样返回
```

看起来很合理 —— 20 字的正文压成标题还是 20 字。但它和"必须压到 N token"
是两件事，混在一起就出鬼：

```
正文 16 token  ->  _heads 原样返回 16 token  ->  仍然装不下  ->  整段丢弃
```

降级逻辑等于不存在。

修复：`_heads(text, target_tokens=N)`。给了目标额度就**必须**压到
`estimate(text) <= N`，与原文长短无关。同时留出 1 token 给结尾的 `…`,
否则压完总是比目标多 1，外层判断永远不通过 —— 这个 off-by-one 我踩了两次。

## 关键实现细节二：预算为负时要保底

must 片段按设计可以超支（见下）。一旦超支，`remaining` 是负数。
此时如果没有保底，所有后续片段都会被判"没空间"，一路丢到只剩 must。

```python
MIN_TAIL = 6
allow = max(remaining, MIN_TAIL) if allow_head_degrade else remaining
```

`MIN_TAIL` 的含义：**即使总预算已经爆了，也要给每个未装片段留 6 token
说一句「这里还有一节」**。模型知道"有东西但没给"和认为"技能就到这儿了"，
是两种完全不同的行为。

## 关键实现细节三：must 超支是设计，不是 bug

`select()` 里 must 片段走一条独立分支，不参与预算判断：

```python
if f.kind == KIND_MUST:
    result.fragments.append(...)     # 无条件
    used += f.tokens
    if remaining < 0:
        result.notes.append("必须片段 %s 让预算超支 %d tokens（按设计保留）")
        result.degraded = True
```

理由：must 里放的是安全约束与前置条件。**超预算最多是报错，
丢约束是模型在没有约束的情况下直接行动。** 两者的代价不对称，
所以宁可让 `tokens > budget`。

但必须**显式记 note 并标 degraded** —— 否则调用方拿到一个"看起来很瘦"
的上下文，以为还有余量，实际上已经超了。

## 拒绝的替代方案

**严格不超预算**：把 must 也压成摘要。听起来"守规矩"，但直接把
"必须检查备份"变成"必须…"，语义完全丢失。

**超预算就报错**：用户没法处理 —— 他不知道是哪个 must 片段太大，
也不知道该删哪条约束。

## 后果

**好处**

- 预算紧时**信息不归零**：每节至少出现一次（摘要或坐标）。
- `tokens > budget` 是显式、带 note、标 degraded 的状态，可被上层发现。
- 降级路径完全确定，无模型调用，可单测。

**代价**

- 极紧预算下总消耗会稳定在「must 之和 + MIN_TAIL × 片段数」，
  比预算大。这一点必须在文档里讲清，否则会被当成 bug 报告。

## 验证

`examples/02_budget_load.py` 打印五档预算的降级阶梯；
`tests/test_pack_loader.py::TestLoader` 覆盖 full / degrade / must 保留 /
指定片段 / 未解析片段 / 自引用截断。
