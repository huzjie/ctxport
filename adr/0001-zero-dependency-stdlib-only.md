# ADR-0001：零第三方依赖，只用 Python 3.8+ 标准库

- 状态：已接受
- 日期：2026-12-11
- 决策者：核心维护组

## 背景

`ctxport` 要在客户内网、CI 容器、开发者笔记本三类环境里跑。前两类环境经常没有外网，
或者 pip 源被镜像成内网私有源、缺少我们依赖的某个版本。历史上同类工具（自研的上下文装配脚本）
最大的落地阻力不是功能不够，而是「装不上」。

我们需要的能力清单：YAML 解析、JSON with comments 解析、glob 匹配、模板渲染、
JSON Schema 子集校验、token 估算。看起来这些都要引第三方库。

## 决策

**不引入任何第三方运行时依赖。** 所有能力用标准库手写，各模块控制在 300 行以内。

具体替代方案：

| 需求 | 常见选择 | 我们的实现 | 取舍 |
| --- | --- | --- | --- |
| YAML | PyYAML | `util/yamlite.py` | 只支持子集，超集语法**报错而非静默忽略** |
| JSONC | json5 / commentjson | `util/jsonx.py` | 词法扫描去注释，保留字符串内 `//` |
| glob | wcmatch / fnmatch | `util/globre.py` | `*` 不跨 `/`，`**` 整段，gitignore 语义 |
| 模板 | Jinja2 | `util/template.py` | 只做 `{{var}}`/`{{#sec}}`/`{{^inv}}`/`{{!c}}` |
| JSON Schema | jsonschema | `util/jsonschema_lite.py` | 关键字白名单，未知关键字报错 |
| token 计数 | tiktoken | `util/tokencount.py` | 字符类别加权估算，误差 ±12% |

测试断言完全用 `unittest`，不引 pytest。

## 关键设计：子集必须"响"

手写子集的经典失败模式是**静默降级**：用户写了 `&anchor` 锚点，我们的解析器当成普通字符串，
结果配置生效了一半，排查半天。所以 `yamlite` 对以下语法**立即抛 `SpecParseError`**：

- tab 缩进（YAML 规范禁止，但很多编辑器自动插入）
- 锚点 `&name` / 别名 `*name`
- 多文档分隔符 `---`
- 复杂键 `? key`

宁可报错，也不要"看起来跑通了"。

## 后果

**好处**

- `pip install ctxport` 永远成功；`git clone && python -m ctxport` 就能跑。
- 单文件打包（`zipapp`）可行，可以直接扔进客户跳板机。
- 没有供应链风险，不需要 Dependabot 收第三方 CVE。

**代价**

- 用户写了不支持的 YAML 特性会报错，需要查文档。我们用错误信息里的
  `code=SPEC_PARSE` + 行号 + 建议来补偿。
- token 估算是近似值，跟真实分词器有偏差。但这本来就不该精确——预算的意义是
  「量级正确 + 稳定可复现」，估算器满足。
- 模板能力弱于 Jinja2，没有 filter 链、没有宏。实践下来内置变量够用。

## 验证

`tests/test_util.py` 中 61 个用例覆盖各 util 模块，包含：
- `yamlite` 对 5 类不支持语法的报错断言
- `globre` 的 gitignore 语义（后者覆盖前者、`!` 排除）
- `template` 的嵌套区块与转义
- `tokencount` 对中英混排的估算区间

回归命令：`python -m unittest tests.test_util -q`
