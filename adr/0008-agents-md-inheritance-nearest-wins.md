# ADR-0008：AGENTS.md 继承链 —— 就近覆盖，规则累加

- 状态：已接受
- 日期：2026-12-11
- 决策者：核心维护组

## 背景

`AGENTS.md` 是给"人+模型"看的协作约定文件。真实仓库里它通常分层：

```
repo/AGENTS.md              全局：技术栈、命令、禁区
repo/src/AGENTS.md          后端：分层约定、错误码规范
repo/src/api/AGENTS.md      接口层：RESTful 命名、鉴权
repo/web/AGENTS.md          前端：组件约定
```

当模型在 `repo/src/api/handlers.py` 里干活时，它需要知道什么？

- 仓库全局的禁区（比如"不许改 `vendor/`"）
- 后端的错误码规范
- 接口层的命名约定

也就是**从根到当前目录的整条链**。但有些东西是替换关系：

- 根 `AGENTS.md` 说"测试用 `pytest`"
- `src/api/AGENTS.md` 说"本目录测试用 `pytest -m api`"

后者应该是**覆盖**前者，而不是两条并存让模型困惑。

## 决策

**沿目录链逐层累加规则，遇到同名键就近覆盖。**

### 数据结构

```python
@dataclass
class AgentsDoc:
    rel: str              # 相对路径，如 "src/api/AGENTS.md"
    depth: int            # 层级，根=0
    scope: str            # 作用域目录，如 "src/api"
    always_apply: bool    # 是否无条件渲染
    rules: Dict[str, str] # 规则键值

@dataclass
class InheritanceChain:
    docs: List[AgentsDoc]   # 按 depth 升序
```

### 合并策略

`InheritanceChain.merge()` 从根往下走，浅的先写、深的覆盖：

```python
def merge(self):
    merged = {}
    for doc in self.docs:          # depth 升序
        for k, v in doc.rules.items():
            merged[k] = v          # 后者覆盖前者
    return merged
```

**规则累加**（键不同则都留）、**就近覆盖**（键相同则深的赢）。

### 什么算"规则"

`frontmatter.py` 把 `AGENTS.md` 的 frontmatter 分成两部分：

- 元信息（保留字）：`name` / `description` / `scope` / `always_apply` / `triggers` 等
- 其余键：全部当规则

```python
RESERVED = {"name", "description", "scope", "always_apply", "triggers", "priority"}
```

这样用户可以自由加 `test_command` / `error_format` / `forbidden_paths`，不用改代码。

### 顶层正文

`AGENTS.md` 的**正文**（frontmatter 之后的部分）整体累加，按层序拼接，
每段前面加一行来源标记：

```
<!-- repo/AGENTS.md -->
# 项目约定
...

<!-- src/api/AGENTS.md -->
# 接口层
...
```

这比"合并成一段"好：模型能看出哪条约束来自哪一层，冲突时知道该信谁。

### 冲突检测

`detect_conflicts(chain)` 找出**同一键在不同层被赋了不同值**的情况：

```python
def detect_conflicts(chain):
    seen = {}      # key -> (value, rel)
    out = []
    for doc in chain.docs:
        for k, v in doc.rules.items():
            if k in seen and seen[k][0] != v:
                out.append(Conflict(key=k, shallow=seen[k], deep=(v, doc.rel)))
            seen[k] = (v, doc.rel)
    return out
```

`ctxport check` 会把冲突列出来。**不报错**——覆盖是合法行为，
但让作者知道"你在深层悄悄改了根的规则"，是有价值的提示。

## 拒绝的替代方案

**只读当前目录的 AGENTS.md** —— 丢失全局约束，模型可能踩"不许改 vendor"的坑。

**全部读进来不合并** —— 冲突时模型自己选，结果不可预测。

**深的完全替换浅的** —— 丢失全局规则。

**用 include 语法显式组合** —— 增加语法负担，且用户得手动维护引用关系。
目录结构本身已经是继承关系，不需要再声明一次。

## 后果

**好处**

- 模型在任意子目录都能拿到完整约束链，且优先级清晰。
- 冲突可见但不阻断，渐进治理。
- 用户加自定义规则零成本。

**代价**

- 深层 `AGENTS.md` 容易"忘记"浅层约定。缓解：`check` 会报冲突。
- 渲染时有冗余（同样的全局规则在多个上下文里重复）。但这本来就是必须的——
  模型看不见的规则等于不存在。

## 验证

`tests/test_parser.py`：
- `test_chain_nearest_wins` — 同名键就近覆盖
- `test_chain_accumulates` — 不同键都保留
- `test_detect_conflicts` — 冲突被识别
- `test_reserved_keys_not_rules` — 保留字不进 rules

`tests/test_render_compile.py`：
- `test_agents_chain_in_output` — 输出里有多层来源标记
