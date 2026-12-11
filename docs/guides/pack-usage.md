# 上下文包使用指南

面向使用者，只讲命令和结果，不解释设计（设计见 `context-packs.md`）。

## 一分钟上手

```bash
# 1. 把工作区里的技能切分成包
ctxport pack build --rebalance

# 2. 看包里有什么
ctxport pack list
ctxport pack show deploy

# 3. 按预算装载，直接拿到可粘贴的上下文
ctxport pack load deploy --budget 2000

# 4. 体检
ctxport pack doctor
```

## 命令详解

### `pack build`

```bash
ctxport pack build [--rebalance] [--dry-run]
```

把工作区里所有 `SKILL.md` 切分成包，写入 CAS（`data/packs/`）与清单
（`data/packs.json`）。

| 选项 | 作用 |
| --- | --- |
| `--rebalance` | 把 must 片段占比压到 75% 以下。**强烈建议** —— 不压的话懒装载收益会被业务写法吃掉 |
| `--dry-run` | 只构建不写盘，用来看会改什么 |

输出示例：

```
✓ 构建完成：12 个包 · 8420 tokens · 47 片段
   新增 3 · 变更 2 · 移除 0
   deploy                       620 tokens  6 片段  must 58%
   review                       410 tokens  4 片段  must 72%
```

### `pack list`

```bash
ctxport pack list [--json]
```

按体积降序列出所有包。用来看"谁最贵"。

### `pack show`

```bash
ctxport pack show <name> [--body]
```

看单个包的片段结构。`--body` 打印正文。

```
包 deploy
  入口 overview · 6 片段 · 620 tokens · must 58% · 指纹 a1b2c3d4e5f6
  [must     ] overview        45 t  deploy 概览
  [must     ] 前置条件           62 t  前置条件
  [must     ] 步骤             180 t  步骤
  [reference] 参数             120 t  参数
  [optional ] 示例             130 t  示例
  [optional ] 常见问题           83 t  常见问题
```

### `pack load`

最常用的命令。

```bash
ctxport pack load <name> \
  [--budget 2000] \
  [--fragment 步骤,参数] \
  [--no-expand] [--depth 2] [--per-pack-budget 800] \
  [--meta] [--json]
```

| 选项 | 说明 |
| --- | --- |
| `--budget` | token 预算。省略 = 全部装载 |
| `--fragment` | 只装指定片段（逗号分隔），会连带装它们的 `requires` |
| `--no-expand` | 不展开 `@pack:` 跨包引用 |
| `--depth` | 引用展开深度，默认 2 |
| `--per-pack-budget` | 被引用包各自的装载预算 |
| `--meta` | 打印装载元信息（实际 token、是否降级） |

**预算很小时总消耗会超过预算** —— 这是设计如此。`must` 片段承载
安全约束，宁可超预算也不丢。`--meta` 会标出 `已降级`。

### `pack explain`

预算不够时，搞清楚"为什么这节没装"。

```bash
ctxport pack explain deploy --budget 120
```

```
包 deploy · 预算 120 · 实际 108 tokens
  ✓ overview         45→45   必须片段（无条件装载）
  ✓ 前置条件           62→62   必须片段（无条件装载）
  ~ 步骤             180→12   预算不足，降级为标题（省 168 tokens）
  ✗ 参数             120→0    预算不足且无降级空间
```

标记含义：`✓` 全文、`~` 降级、`✗` 未装载。

### `pack doctor`

每条命令里最有用的一个。8 项检查：

```bash
ctxport pack doctor [--rebalance]
```

| 检查项 | 关注什么 |
| --- | --- |
| `manifest` | 清单存在且非空 |
| `entries` | 条目字段齐全、shard 格式正确 |
| `cas` | 清单里的对象都在磁盘上 |
| `drift` | 源码改了但没重建 |
| `graph.cycles` | 跨包引用成环 |
| `graph.dangling` | 引用了不存在的包 |
| `aliases` | 别名冲突（一个别名指向多个包） |
| `must_ratio` | must 占比过高（>90% 懒装载无效） |

退出码：0 全绿，5 有 FAIL。

### `pack graph`

```bash
ctxport pack graph [--json]
```

看跨包引用图：节点数、边数、拓扑序、悬空引用、环。

### `pack savings`

上线前算账用的。

```bash
ctxport pack savings [--selected 1] [--budget 4000] [--detail brief]
```

```
包数 50 · 索引态 650 t · 全文态 124000 t · 按需 2800 t
  单包预算 3800 t · must 占比 34%
  相对全文态 2.3% · 相对索引态 4.31x
```

如果 `相对全文态` 没有明显小于 100%，说明这套东西对你的技能库没价值 ——
通常是 `must_ratio` 太高，先跑 `build --rebalance`。

### `pack verify`

```bash
ctxport pack verify [--limit 100]
```

逐个校验 CAS 对象的 CRC 与地址。CI 里建议加。

### `pack gc`

```bash
ctxport pack gc [--apply] [--grace-days 7]
```

**默认 dry-run**。加 `--apply` 才真删。

```
计划回收 128 个对象 · 可释放 842.3 KB（宽限期 7.0 天）
   dry-run：加 --apply 才会真正删除
```

## 在技能里写引用

```markdown
## 前置条件

上线前先看 @pack:checklist。

细节见 @pack:build#命令 。
```

三条语法规则：

| 写法 | 含义 |
| --- | --- |
| `@pack:name` | 引用整包（入口片段起） |
| `@pack:name#frag` | 引用指定片段 |
| `@pack:<有空格的名字>` | 名字含空格时用尖括号 |
| `@@pack:x` | 字面量，不解析 |

**代码块与行内代码里的引用不生效** —— 那是示例。
**中文标点会自动终止**，`@pack:checklist。` 能正确解析。

## 常见问题

**Q：预算给 500，为什么装出来 800 token？**

`must` 片段超预算。看 `pack explain` 会标"必须片段（无条件装载）"。
这是刻意设计：安全约束不能因为预算紧就丢。

**Q：`doctor` 报 `must_ratio` 警告怎么办？**

```bash
ctxport pack build --rebalance --apply
```

或者手工把不必要的 `## 步骤` 类标题改成 `## 参考步骤`（会被判为 reference）。

**Q：`drift` 一直报同一个包？**

源码改了没重建。`ctxport pack build`。如果一直报，可能是文件权限问题
导致读出来的内容和你以为的不一样，用 `pack show <name> --body` 核对。

**Q：别名冲突怎么解？**

给其中一个包加更精确的别名，或直接改用完整 pack_id。
`pack doctor` 会列出冲突的候选。
