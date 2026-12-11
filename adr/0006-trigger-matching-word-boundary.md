# ADR-0006：触发匹配用词边界 + CJK 长度阈值，不用子串

- 状态：已接受
- 日期：2026-12-11
- 决策者：核心维护组

## 背景

触发匹配是"技能选择"的第一道筛子。天真的实现是 `if trigger in query`：

```python
if "test" in query:        # query = "show me the latest release"
    select("test-run")     # 误命中！"latest" 里有 "test"
```

真实踩到的坑。`test` 是最高频的触发词之一，子串匹配会命中 `latest` / `contest` /
`greatest` / `protest`，导致测试技能在完全不相关的场景被拉进来，白白吃掉预算。

中文方向还有一个对称问题：`"部署"` 是两个字，用词边界思路处理不了（中文没空格），
但如果不加约束，单字触发词会命中一切。

## 决策

**ASCII 用词边界匹配，CJK 用长度阈值 + 整串包含，两者共用一套评分。**

### ASCII 词边界

```python
def contains_word(text_lower, word_lower):
    idx = 0
    n = len(word_lower)
    while True:
        i = text_lower.find(word_lower, idx)
        if i < 0:
            return False
        before = text_lower[i - 1] if i > 0 else ""
        after = text_lower[i + n] if i + n < len(text_lower) else ""
        if not _is_word_char(before) and not _is_word_char(after):
            return True
        idx = i + 1

def _is_word_char(c):
    return bool(c) and (c.isalnum() or c == "_")
```

要点：
- 边界字符判定只用 `isalnum()` + `_`，跟常见分词器一致。
- 循环 `idx = i + 1` 而不是 `i + n`：重叠出现时（`aaaa` 找 `aa`）不会漏。
- 首尾端视为边界（`before`/`after` 为空串时 `_is_word_char` 返回 False）。

验证：`test` 匹配 `run test now` / `test`，不匹配 `latest` / `contest`。
`deploy` 匹配 `deploy-prod`（`-` 不是词字符）。

### CJK 长度阈值

中文没有词边界概念，所以换一个约束维度：**触发词至少 N 个字符**。

```python
MIN_CJK_TRIGGER = 2
```

- 长度 ≥2 的 CJK 触发词：直接用整串 `in` 包含判断。
- 长度 =1 的：**丢弃**，并在 `check` 时警告"触发词过短，会被忽略"。

实际影响：`"部署"` 命中 `"帮我部署到测试环境"`；`"部署"` 不会命中 `"机关布置"`（当然
这是正常的中文歧义，接受）。而 `"库"` 这种单字触发词被拦住，否则命中一切。

### 评分

命中不算"选中"，还要打分排序：

```python
def score(skill, query, cwd_rules):
    s = 0.0
    for t in skill.triggers:
        if match(t, query):
            s += 1.0
            # 更长的触发词更可信
            s += 0.1 * min(len(t), 8)
    # cwd 的 AGENTS.md 规则命中加权更高（位置相关的意图更强）
    for r in cwd_rules:
        if match(r, query):
            s += 2.0
    return s
```

排序键（`index/planner.py`）：

```python
key = (
    0 if skill.always_apply or skill.forced else 1,   # always 优先
    -trigger_score,                                   # 触发分高优先
    skill.priority,                                   # 数值小=优先
    dependency_layer,                                 # 依赖浅的优先
    skill.id,                                         # 最终按 id 定序，保证稳定
)
```

最后那个 `skill.id` 是**确定性兜底**（见 ADR-0004）——所有前置键相等时必须有个
确定的分出先后的依据，否则排序结果依赖输入顺序。

### 可选模糊匹配

```yaml
triggers:
  fuzzy: true
  max_edit_distance: 1
```

开启后，ASCII 触发词允许编辑距离 1（`deploi` → `deploy`）。
`edit_distance(a, b, cap)` 带上限提前退出：`abs(len(a)-len(b)) > cap` 直接返回
`cap + 1`，避免 O(n²) 白算。

默认**关闭**。理由：拼写错误的收益小于误命中的代价，多数场景模型复述用户原话
不会拼错。

## 拒绝的替代方案

**正则 `\b`** —— Python 的 `\b` 把 CJK 字符也当词字符，`\b部署\b` 在
`"帮我部署"` 里匹配不上（前面 `我` 是词字符）。自己写判定更可控。

**分词后再匹配** —— 要引分词库，违反 ADR-0001；且中文分词的边界本身就模糊。

**embedding 相似度** —— 见 ADR-0002 的否决理由。

**纯 TF-IDF** —— 需要语料库，且对小规模技能集效果不如手工 triggers。

## 后果

**好处**

- 误命中率大幅下降（`latest` 类问题彻底消失）。
- 触发词质量有机器检查：`ctxport check` 会报"触发词过短"、"triggers 为空"。
- 结果排序确定，可回归。

**代价**

- 用户想命中 `deployment` 必须在 triggers 里同时写 `deploy` 和 `deployment`。
  这是显式成本，但换来的是可控性。文档里明确说了。
- 中文两字门槛会拦住某些真实两字词之外的场景（比如 `"库"`），但那本来也不该用。

## 验证

`tests/test_index.py`：
```python
def test_contains_word_no_substring(self):
    self.assertFalse(contains_word("latest release", "test"))
    self.assertTrue(contains_word("run test now", "test"))
    self.assertTrue(contains_word("test", "test"))
    self.assertTrue(contains_word("deploy-prod", "deploy"))

def test_short_cjk_trigger_ignored(self):
    # "库" 长度 1，不参与匹配
    ...
```

`tests/test_render_compile.py`：
- `test_explain_shows_triggers` — `explain` 输出里能看到命中的具体触发词
