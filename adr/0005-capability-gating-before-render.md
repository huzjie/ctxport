# ADR-0005：能力门控 —— 依赖声明先于正文渲染

- 状态：已接受
- 日期：2026-12-11
- 决策者：核心维护组

## 背景

一个技能经常隐含前提："要迁移数据库，你得先能连上库"。传统写法是在正文里
加一句"请确保数据库连接可用"。这句话模型经常忽略——它看到 SKILL.md 就动手了，
然后在一堆报错里摸索。

更糟的情况：技能需要某个 MCP 工具（比如 `postgres-query`），但当前工作区
根本没配这个 server。模型会幻觉出这个工具、编造参数、调一个不存在的东西。

## 决策

**技能显式声明能力需求，编译期先过闸，闸不过就不渲染正文（或按策略处理）。**

### 声明侧

```yaml
---
name: migrate-db
description: 迁移数据库 schema 到目标版本
triggers: [迁移, migrate, schema]
requires_capabilities: [database, backup]
requires_tools: [postgres.query, postgres.ddl]
---
```

能力（capability） 是抽象标签，工具（tool） 是具体的 MCP 工具名。
两者分开：能力描述"我需要什么条件"，工具描述"我要调什么"。

能力由工作区清单提供：

```json
// ctxport.manifest.json
{
  "provided_capabilities": ["filesystem", "database", "shell"],
  "exclude": ["legacy/**"]
}
```

### 门控侧

`index/capability.py:evaluate()` 返回 `GateResult`：

```python
@dataclass
class GateResult:
    skill_id: str
    ok: bool
    missing_capabilities: List[str]
    missing_tools: List[str]
    reason: str
```

`gate()` 对全部候选跑一遍，行为由配置控制：

```yaml
capabilities:
  unknown_policy: error    # error | warn | ignore
```

三种策略：

| 策略 | 行为 | 适用 |
| --- | --- | --- |
| `error` | 缺失即 `MissingCapability` 异常，退出码 3 | CI 严格校验、发布前把关 |
| `warn` | 渲染时输出 `> ⚠ 缺少能力: database`，正文仍给 | 探索期、逐次收紧 |
| `ignore` | 完全不管 | 只当渲染器用，不做治理 |

**默认 `warn`**。理由：`error` 会让存量仓库第一次接入时全线爆红，用户就放弃了；
`warn` 给出可见信号但不阻断，用户看到提示后自然会去补 manifest。

### 关键设计：门控在渲染前，不是渲染后

顺序是 `扫描 → 规划 → **门控** → 渲染 → 预算`。

门控失败时：

- `error` — 直接抛出，什么都不渲染。
- `warn` — 技能仍进入选中集，但在渲染时**正文前置一条警告块**，且
  `skill.body_eligible = False` 让它不参与"正文占用预算"的计算。

这个顺序很重要。如果先渲染再门控，预算已经被"注定要被拦掉"的技能吃掉了，
后面的技能会被无谓地降级。

## 拒绝的替代方案

**在正文里写"请先确认 X"** —— 模型不可靠，且无法机器校验。

**让模型自己检查环境** —— 多一个往返，且模型经常自信地认为"环境应该没问题"。

**依赖图隐式推断能力** —— 从 `dependencies` 推。不成立：两个技能可以都没依赖
但都需要数据库。能力必须显式声明。

## 后果

**好处**

- 幻觉工具的根源被掐掉：缺工具的技能根本不渲染。
- CI 可以卡：`ctxport capabilities --strict` 在 PR 里当门禁。
- 团队可以看清"这个仓库实际需要哪些能力"，便于环境标准化。

**代价**

- 技能作者要多写两行 frontmatter。可通过 `ctxport doctor` 提示"该技能引用了
  未声明的工具"来辅助。
- `provided_capabilities` 需要人工维护清单。文件系统类能力可自动推断
  （`filesystem` 总是可用），其余要写。

## 验证

`tests/test_index.py`：
- `test_gate_blocks_on_missing_capability` — `error` 策略下缺能力抛异常
- `test_gate_warn_keeps_body` — `warn` 策略下正文仍渲染但带警告
- `test_declared_but_unused` — 声明了但从未在正文提到的能力会被报告
- `test_missing_tools_detected` — `requires_tools` 缺失被识别

`tests/test_render_compile.py`：
- `test_glass_blocks_on_missing_capability` — 端到端：`needy` 技能配
  `triggers: 迁移`，query `"帮我迁移数据库"` 触发但被拦
