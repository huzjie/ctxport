# ADR-0011：配置分层合并 —— 列表替换、`key+` 追加

- 状态：已接受
- 日期：2026-12-11
- 决策者：核心维护组

## 背景

配置来自多层，越往后越具体：

```
内置默认 → 用户全局 (~/.config/ctxport/config.yaml)
        → 仓库 (ctxport.yaml)
        → profile (configs/presets/xx.yaml)
        → 环境变量 (CTXPORT_*)
        → CLI 参数
```

每层都可能只写一部分。合并规则决定了"用户能不能只写一行就覆盖掉默认列表"。

## 决策

**字典深合并；列表默认整段替换；`key+` 后缀表示追加；`None` 表示跳过。**

### 规则表

| 场景 | 行为 | 例子 |
| --- | --- | --- |
| dict ↔ dict | 递归深合并 | `budget: {total: 1}` + `budget: {reserve: 2}` → 两个都在 |
| list ↔ list | **整段替换**（默认） | `triggers: [a]` + `triggers: [b]` → `[b]` |
| `key+` ↔ list | 追加 | `triggers+: [b]` → `[a, b]` |
| value = `None` | 跳过（保留浅层值） | 用于环境变量未设置时 |
| dict ↔ `None` | 清空为 `{}` | 显式要清空时 |
| 类型不匹配 | 深层的赢 | `x: 1` + `x: {a: 2}` → `{a: 2}` |

### 为什么列表默认替换而不是追加

反直觉，但正确。考虑用户想"只用一个技能"：

```yaml
# 仓库配置
skills:
  include: [deploy, test-run, migrate-db]
```

```yaml
# 用户的 override，想只留 deploy
skills:
  include: [deploy]
```

如果是追加，结果是 `[deploy, test-run, migrate-db, deploy]`——用户删不掉东西。
列表替换让"覆盖"成为一个自然动作，追加作为一个显式选择（`include+`）。

Python 生态里 `dict.update` 对列表就是替换，跟直觉一致。反而"智能合并列表"
是实现者自作聪明、用户最难预测的行为。

### `key+` 语法

```yaml
skills:
  include+: [hotfix]
```

解析时（`config/merge.py`）：

```python
def deep_merge(base, override):
    if not isinstance(base, dict) or not isinstance(override, dict):
        return override
    out = dict(base)
    for k, v in override.items():
        if k.endswith("+"):
            real = k[:-1]
            cur = out.get(real)
            if isinstance(cur, list) and isinstance(v, list):
                out[real] = cur + v
            else:
                out[real] = v
            continue
        if v is None:
            continue
        cur = out.get(real if False else k)
        if isinstance(cur, dict) and isinstance(v, dict):
            out[k] = deep_merge(cur, v)
        else:
            out[k] = v
    return out
```

要点：
- `+` 后缀只对列表有意义，非列表时退化成赋值。
- `None` 直接 `continue`，让 `CTXPORT_BUDGET_TOTAL=` 这种空环境变量不破坏配置。
- 递归只发生在 dict↔dict；类型不一致时深层整段赢。

### 环境变量映射

```yaml
# CTXPORT_BUDGET_TOTAL=32000
# 映射为 budget.total = 32000
```

实现：`CTXPORT_A_B_C` → `a.b.c`，值尝试 `int` / `float` / `true|false` / `null`，
最后回落字符串。这样 `CTXPORT_SKILLS_INDEX=false` 能正确变成布尔 `False`。

### 校验分两阶段

**先合并，后校验**——而不是每层各自校验。理由：单层可能不完整，
但合并后完整。只在最终结果上校验，错误信息才对用户有指导意义。

例外：**枚举值必须在出现时立即校验**。因为"浅层写了非法值、深层覆盖成合法值"
如果只在最后校验就不会报错，用户以为自己写的非法值生效了。所以 `one_of()`
在合并前对每层做"如果显式出现了就检查"：

```python
def one_of(value, allowed, field, default):
    if value is None:
        return default
    if value not in allowed:
        raise ConfigSchemaError("%s 必须是 %s 之一，得到 %r" % (field, allowed, value))
    return value
```

这个坑也踩过：早期 `one_of` 对非法值静默回落 `default`，于是
`strategy: whatever` 不报错、悄悄用了 `shrink-flex`。用户永远不知道自己的配置没生效。
现在改为"显式非法值必报错"。

### 未知键报错

`config/schema.py` 有 `TOP_KEYS` 白名单。写了 `budegt: ...`（拼错）会报：

```
ConfigSchemaError: 未知配置项 'budegt'，你是不是想写 'budget'？
                  可用项: budget, skills, tools, agents, templates, ...
```

拼写建议用 difflib 级别的简单编辑距离（`util` 里已有 `edit_distance`）。
这条比"静默忽略未知键"重要得多——静默忽略时用户会以为配置生效了。

## 拒绝的替代方案

**列表智能合并（去重合并）** —— 用户无法删除。见上文。

**JSON Merge Patch (RFC 7386)** —— 语义类似（`null` 删除），但中文用户
不熟悉，且我们的 `None` 选择是"跳过"而非"删除"，更符合环境变量场景。

**每层独立校验** —— 单层不完整时误报。

**未知键静默忽略** —— 拼写错误无感知。

## 后果

**好处**

- 用户覆盖列表是一行的事。
- 追加也有明确语法。
- 拼错键立刻知道。

**代价**

- 用户想追加时容易忘写 `+`，误以为覆盖了。文档里给对照表（`configs/schemas/merge-examples.md`）。
- `key+` 是自定义语法，不是标准 YAML 语义。但它只是键名的一部分，任何 YAML
  解析器都能读，不会破坏兼容性。

## 验证

`tests/test_config.py`：
- `test_deep_merge_dict` — 递归合并
- `test_list_replaced` — 列表替换
- `test_list_append_with_plus` — `+` 追加
- `test_none_skipped` — `None` 跳过
- `test_dict_none_clears` — `None` 清空 dict
- `test_unknown_key_error` — 未知键报错
- `test_one_of_rejects_invalid` — 显式非法值报错（不是回落默认）
