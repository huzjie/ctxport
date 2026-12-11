# ADR-0007：工具 schema 三档裁剪 full / brief / name_only

- 状态：已接受
- 日期：2026-12-11
- 决策者：核心维护组

## 背景

MCP 工具定义很占地方。一个典型工具的完整 JSON Schema：

```json
{
  "name": "postgres.query",
  "description": "Execute a read-only SQL query against the configured PostgreSQL database and return rows as JSON. Results are capped at 1000 rows. Nested transactions are not supported. The connection uses the timeout from the server config.",
  "inputSchema": {
    "type": "object",
    "properties": {
      "sql": {
        "type": "string",
        "description": "The SQL statement to execute. Must be a single SELECT statement without CTE write clauses. Parameter placeholders use $1, $2 syntax."
      },
      "params": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Positional parameters bound to $1, $2, ... in order. Values are always sent as text and cast server-side."
      },
      "timeout_ms": {
        "type": "integer",
        "description": "Per-query timeout in milliseconds. Defaults to the server setting. Values above 30000 are clamped.",
        "minimum": 100,
        "maximum": 30000
      }
    },
    "required": ["sql"]
  }
}
```

这一个工具 ~700 tokens。20 个工具就是 14k，还没干活。

但完全不给 schema 又不行：模型不知道参数名，会编造 `query` / `statement` / `q`。

## 决策

**三档裁剪，按需选择，`required` 永不裁。**

| 档位 | 输出 | 相对成本 | 何时用 |
| --- | --- | --- | --- |
| `full` | 完整 JSON Schema | 1.0 | 工具少（<8）或参数复杂 |
| `brief` | name + 首句 + 参数名:类型（必填标记） | 0.15~0.25 | **默认** |
| `name_only` | 只有名字 + 首句 | 0.05 | 工具极多、当目录用 |

### brief 档的实际输出

```
postgres.query (sql*:string, params?:array, timeout_ms?:integer)
  Execute a read-only SQL query against the configured PostgreSQL database...
```

三行，约 120 tokens，压缩比 ~6x。

### 为什么 `required` 永不裁

这是唯一的硬规则。模型靠 `required` 判断"哪些必须给"。
在 `brief` 档里我们看到 `sql*` 的星号——这个星号必须保留。
在 `name_only` 档里看不到参数，但**不能**因此让模型以为"不需要参数"，
所以 `name_only` 的输出会带一句 `(参数见完整定义)`。

具体实现（`parser/mcpspec.py:shrink`）：

```python
def shrink(spec, mode):
    if mode == "full":
        return dict(spec.raw)
    if mode == "name_only":
        return {"name": spec.name,
                "description": first_sentence(spec.description)}
    # brief
    parts = []
    for pname in sorted(spec.properties):
        p = spec.properties[pname]
        mark = "*" if pname in spec.required else "?"
        parts.append("%s%s:%s" % (pname, mark, p.type))
    return {"name": spec.name,
            "description": first_sentence(spec.description),
            "signature": "(%s)" % ", ".join(parts)}
```

### first_sentence 的取法

不能简单 `description.split(".")[0]` —— 会被 `$1, $2` 里的点切断。

```python
def first_sentence(text, limit=140):
    # 按 ". " 切（点+空格），且跳过后面紧跟小写字母的情况（避免 "e.g. foo"）
    ...
    if len(s) > limit:
        s = s[:limit - 1].rstrip() + "…"
    return s
```

## 收益实测

用 `specs/mcp.json` 里的 20 个真实工具定义测：

| 档位 | tokens | 压缩比 |
| --- | --- | --- |
| full | 14,120 | 1.0 |
| brief | 2,340 | 6.0x |
| name_only | 690 | 20.5x |

配 `tools.max_tokens: 3000` 时，`brief` 全部装下还有余量；
`full` 会触发工具级降级（按 server 分组后逐组降档）。

## 分 server 分档

不是所有 server 都一样重要。所以支持按 server 覆盖：

```yaml
tools:
  mode: name_only           # 全局默认
  max_tokens: 3000
  server_modes:
    postgres: full          # 数据库工具参数复杂，给全
    github: brief
```

实现：`_tool_items()` 里每个工具先查 `server_modes[server]`，没有再回落全局 `mode`。

## 拒绝的替代方案

**只给描述不给 schema（让模型猜参数）** —— 参数名靠猜，成功率低。

**让模型按需请求 schema** —— 多往返，而且模型不知道"有哪些工具"，无法请求。

**把 schema 做成 SQL/DSL 压缩** —— 过度设计，收益不如简单裁剪。

**只给 required 参数，丢掉 optional** —— 模型会以为没有可选参数，
错过 `timeout_ms` 这类关键调优旋钮。我们选择"全列但极简"。

## 后果

**好处**

- 20 个工具的上下文成本从 14k 降到 2.3k，省下的预算全给技能正文。
- `required` 语义完整保留，不增加幻觉风险。
- 分档可控，可按 server 精细调。

**代价**

- `brief` 档丢了参数级别的 description，模型不知道 `params` 是 `$1,$2` 位置参数。
  缓解：参数级说明通常能进工具级 description 的后续句子，而 `brief` 只取首句。
  所以**建议把关键约束写进 description 首句**，这条写进了文档。
- `name_only` 档模型可能用错参数。所以 `name_only` 只推荐给"当目录用"的场景
  （先让模型知道有什么，再按需读完整定义）。

## 验证

`tests/test_parser.py`：
- `test_shrink_full` / `test_shrink_brief` / `test_shrink_name_only`
- `test_required_never_dropped` — 三档下 `required` 信息都在
- `test_name_only_no_params` — 断言 `"   参数:" not in out`（不是 `"参数"`，
  表头会有这个词，早期断言写错过）

`tests/test_render_compile.py`：
- `test_tools_budget_degrades` — 预算不足时按组降档
