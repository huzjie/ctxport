# ctxport

**可移植智能体上下文的编译与装载器。** 零依赖、纯 Python 标准库。

把散落在 `AGENTS.md` / `SKILL.md` / `mcp.json` 里的智能体上下文，
编译成一份**预算内、可复现、可审计**的上下文文档；再把技能正文切成
**按需装载**的片段包，让「技能库有 200 个技能」这件事不再等于「上下文 400k」。

```
python -m ctxport compile --query "把服务部署到测试环境"
python -m ctxport pack load deploy --budget 2000
```

## 它解决什么

技能库的规模演化有一个明确的断点：

| 技能数 | 朴素做法 | 上下文成本 | 结果 |
| --- | --- | --- | --- |
| 3~5 | 全部正文塞进 prompt | 8k | 没问题 |
| 30 | 还是全塞 | 60k | 开始卡预算 |
| 200 | ？ | 400k | 不可能 |

两阶段加载（先给索引、再按需取正文）解决了一半。`ctxport` 补上另一半：
**正文取回来之后也不要全给**。

一个 3000 token 的技能，实际用到的往往只有两节。全给意味着 70% 的预算浪费，
而浪费的代价是模型能看到的其它信息变少。

实测（`python examples/05_savings_math.py`，每技能 6 节约 2.4k token）：

| 技能数 | 索引态 | 全文态 | 按需装载 | 相对全文态 |
| --- | --- | --- | --- | --- |
| 10 | 130 t | 24k t | 2.5k t | 10.3% |
| 50 | 650 t | 124k t | 2.8k t | 2.3% |
| 200 | 2.6k t | 496k t | 3.8k t | 0.8% |

关键不是"省了 90%"，而是**按需装载的成本几乎不随技能总数增长**：
把 O(n) 变成了 O(1)。

## 核心能力

**① 预算内编译，永不因超预算而失败**
四级保真度水位 `full → trim → outline → head`，逐级降级直到装进预算。
每一级都带单调性守卫：`outline` 的结果绝不比 `trim` 更长。
（第一版漏了这个守卫，出现"删正文反而变长"。）

**② 按需装载，降级不是丢弃**
包内片段分三档降级：`全文 → 首句摘要 → 一行坐标 → 才丢`。
`must` 片段（安全约束、前置条件）**无条件装载，允许超预算** ——
超预算最多报错，丢约束会让模型在无约束下行动。

**③ 内容寻址存储，任意版本可回溯**
地址 = 规范序列化字节的 SHA-256。信封带 magic + 压缩标志 + 原始长度 + CRC32，
读到即校验，损坏明确报错，绝不"大概能解析就用"。

**④ 零依赖**
不 import 任何第三方包。`python -c "import ctxport"` 就能证明 ——
CI 里这条是硬门禁。

**⑤ 完全确定性**
runtime 以下不许 import `time` / `random`。同一份工作区、同一个 query，
两次编译逐字节相同。所以它能进 CI、能做快照测试、能进 git。

## 安装

不需要安装。Python 3.8+ 直接跑：

```bash
git clone <repo> && cd ctxport
python -m ctxport doctor
```

## 快速上手

### 1. 编译当前工作区的上下文

```bash
cd your-agent-workspace
python -m ctxport compile
# → dist/CONTEXT.md + dist/context-plan.json
```

### 2. 构建技能包并看收益

```bash
python -m ctxport pack build --rebalance
python -m ctxport pack savings
```

### 3. 按预算装载

```bash
python -m ctxport pack load deploy --budget 2000
python -m ctxport pack explain deploy --budget 2000   # 为什么这节没装
```

## 命令一览

| 命令 | 作用 |
| --- | --- |
| `compile` | 编译上下文并落盘 |
| `check` | 静态检查：模板/依赖/能力/工具/预算 |
| `explain` | 解释技能选择：为什么选了这个 |
| `budget` | 预算明细与降级情况 |
| `tools` / `capabilities` | 工具清单与能力矩阵 |
| `doctor` | 环境与工作区自检（21 项） |
| `gateway` | 启动 HTTP 网关 |
| `bench` | 基准测试 |
| **`pack build`** | 切分技能为包，写入 CAS + 清单 |
| **`pack load`** | 按预算装载一个包 |
| **`pack explain`** | 逐片段解释装载决策 |
| **`pack doctor`** | 包健康体检（8 项） |
| **`pack graph`** | 跨包引用图（拓扑序/悬空/环） |
| **`pack savings`** | 懒装载收益估算 |
| **`pack gc`** | 回收不可达对象（默认 dry-run） |

## 可复用的工程思路

这个项目里值得直接搬走的东西（不是"最佳实践"，是"踩过才知道"）：

### 内容寻址 + 信封，两层职责不能混

```
地址  = 这是什么内容（文件名）
信封  = 这个文件完不完整（文件头）
指纹  = 这个包的逻辑身份（清单字段）
```

混用的后果：把裸字节直接写盘，`verify` 拿到的是信封不是内容，校验恒失败。

### 规范化序列化必须一次定死

```python
json.dumps(obj, ensure_ascii=False, sort_keys=True,
           separators=(",", ":"))   # 不带尾随换行
```

任何一条放松（`sort_keys`、`separators`、尾随 `\n`），同一份内容会算出
两个哈希，缓存彻底失效。`ensure_ascii=False` 对中文文档尤其重要：
`\u90e8\u7f72` 和 `部署` 都是合法 JSON，字节数差 4 倍。

### 降级要"少给细节"，不是"整段消失"

```python
# 错误：按预算切两堆，切到就停
keep, drop = split(pack, budget)

# 正确：全文 → 摘要 → 坐标 → 才丢
if f.kind == MUST:     装全文（允许超预算）
elif 装得下:           装全文
elif 摘要装得下:        装摘要
elif 一行坐标装得下:     装坐标
else:                 记录到 dropped（并标 degraded）
```

第一版用前者，预算 20 时把"回滚必须先确认上一版可用"整段丢了。
装载结果看起来"正常"，只是少了一节 —— 这比报错危险得多。

### 短文本"不降级"和"必须压到 N token"是两件事

```python
# 错误：够短就原样返回
if len(src) <= 60: return src
# 后果：16 token 的正文原样返回 → 仍然装不下 → 整段丢弃
#      降级逻辑形同虚设
```

正确：给了 `target_tokens` 就必须压到目标以下，与原文长短无关。
外加留 1 token 给结尾的 `…`（这个 off-by-one 我踩了两次）。

### 引用语法的终止符必须含中文标点

```python
_ID_STOP = set(" \t\r\n`'\"),;]}<>"
               "。，、；：？！（）【】《》「」『』…—")
```

`见 @pack:checklist。` 会被解析成包名 `checklist。`，报错信息里句号
明明白白显示着，但没人会想到那是原因。注意英文 `.` **不能**加
（`@pack:svc@v1.2` 的版本号要用）。

### 图里「被引用」不等于「已定义」

```python
def add_edge(src, dst):
    self.add_node(src)
    self.add_node(dst)   # ← 悬空引用、自环全查不出来了
```

要拆成两个集合：`_edges`（邻接表，允许悬空目标）和 `_defined`（真有定义）。
另外自环不能进邻接表，否则拓扑排序会因为"自己依赖自己"整张图都排不出来。

### 拓扑序的入度加在 `src` 上，不是 `dst`

边 `A -> B` 表示「A 引用 B」，语义是 **B 必须先装**。
所以 `A` 才有未满足依赖：

```python
for src, _dst in edges:
    indeg[src] += 1
```

写反了 `a→b→c` 会输出成 `a,b,c` 而不是 `c,b,a`，装载时先装依赖方。

### GC 的宽限期是保险丝，不是优化

`build` 先写 CAS、后写清单。这中间跑 GC，新对象会被判成不可达。
宽限期（默认 7 天）把这类窗口从"随时可能发生"压到"必须连续错 7 天"。

而且默认 dry-run —— 误删的代价（静默返回旧内容）远大于多占几 MB 磁盘。

## 项目结构

```
ctxport/
├── ctxport/                # 主包（零依赖）
│   ├── discovery/          # 扫描与解析 AGENTS/SKILL/mcp.json
│   ├── index/              # 技能索引：触发匹配、依赖图、规划
│   ├── budget/             # 四级预算水位与降级
│   ├── render/             # 模板渲染、范围切片
│   ├── compile/            # 编译主流程
│   ├── gateway/            # HTTP 网关 + 单飞缓存
│   ├── ops/                # doctor / bench / 一致性检查
│   └── pack/               # ★ 上下文包子系统
│       ├── model.py        # 数据结构与不变量
│       ├── splitter.py     # 按二级标题切分 + kind 分类
│       ├── integrity.py    # 规范化序列化、信封、地址、CRC
│       ├── store.py        # 内容寻址存储（CAS）
│       ├── manifest.py     # 清单读写与校验
│       ├── refs.py         # 引用语法状态机
│       ├── resolver.py     # 别名解析
│       ├── linker.py       # 跨包引用图、拓扑序、环检测
│       ├── loader.py       # 选择性装载 + 降级 + 引用展开
│       ├── gc.py           # 可达性分析与回收
│       └── metrics.py      # 装载收益度量
├── tests/                  # 405 条单测
├── examples/               # 5 个可跑示例
├── adr/                    # 17 条架构决策记录
├── docs/guides/            # 设计说明 + 使用指南
├── configs/presets/        # lean / balanced / rich / ci 四档预设
├── tools/                  # 体检与引用审计脚本
└── deploy/                 # Docker / K8s / Helm / systemd / nginx
```

## 测试

```bash
python -m unittest discover -s tests -q     # 405 条
python -m ctxport doctor                     # 21 项自检
python -m ctxport pack doctor                # 8 项包体检
for f in examples/*.py; do python "$f"; done # 5 个示例
```

CI 在 Ubuntu / Windows / macOS × Python 3.8 / 3.10 / 3.12 上跑全矩阵，
并且第一条步骤是 `python -c "import ctxport"` —— 用来证明零依赖。

## 设计文档

| 文档 | 内容 |
| --- | --- |
| `docs/guides/context-packs.md` | 为什么这么做、8 个踩过的坑 |
| `docs/guides/pack-usage.md` | 命令用法与常见问题 |
| `adr/0012` | 内容寻址 + 信封，为什么不用按名覆盖 |
| `adr/0013` | 为什么按二级标题切，不按长度切 |
| `adr/0014` | 降级阶梯：少给细节 vs 整段消失 |
| `adr/0015` | GC 为什么默认 dry-run、宽限期为什么必要 |
| `adr/0016` | 引用终止符为什么必须含中文标点 |
| `adr/0017` | 图里「被引用」为什么不是「已定义」 |

## 许可

MIT
