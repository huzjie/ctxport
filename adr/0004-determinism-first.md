# ADR-0004：确定性优先 —— 禁用 time/random/hash

- 状态：已接受
- 日期：2026-12-11
- 决策者：核心维护组

## 背景

上下文装配是个**纯函数**：同样的工作区 + 同样的配置 + 同样的 query，
应该产出字节完全相同的 `CONTEXT.md`。

为什么这件事重要？三个具体场景：

1. **代码评审**。`dist/CONTEXT.md` 提交进仓库或贴进 PR，reviewer 要能看出
   "这次改动让上下文多了 800 tokens"，而不是被一堆无意义 diff 淹没。
2. **回归测试**。测试断言具体字符串，任何抖动都会让 CI 红。
3. **故障复现**。用户报"上次生成的上下文里没有 deploy 技能"，
   我们必须能一模一样地重现。

Python 里到处都是隐式不确定性：`hash()` 随机化（PYTHONHASHSEED）、
`set` 迭代顺序、`time.time()`、`random`、`os.listdir` 顺序、dict 在不同版本的行为。

## 决策

**核心路径上禁用一切非确定源，需要"随机"或"时间"的地方用自研可复现替代。**

### 1. 哈希：不用 `hash()`，用 `hashlib.sha256`

```python
# 错：跨进程不稳定
key = hash((name, body))

# 对：稳定
key = hashlib.sha256((name + "\x00" + body).encode()).hexdigest()
```

`util/hashing.py` 提供：

- `sha256_text(s)` / `short(s, n=12)` — 内容指纹
- `fold(parts)` — **带长度前缀**的序列折叠，避免 `("ab","c")` 与 `("a","bc")` 撞键
- `hamming_hex(a, b)` — 十六进制串的汉明距离，用于近似去重
- `merkle(leaves)` — 目录树指纹

长度前缀这个细节很重要。朴素拼接 `"".join(parts)` 在同构序列里会冲突：

```
fold(["ab", "c"])  -> sha256("ab" + "c")   = sha256("abc")
fold(["a", "bc"])  -> sha256("a" + "bc")   = sha256("abc")   # 撞了
```

带前缀后：

```
fold(["ab", "c"])  -> sha256("2:ab1:c")
fold(["a", "bc"])  -> sha256("1:a2:bc")    # 不同
```

### 2. 随机：不用 `random`，用 32 位 LCG

`util/lcg.py`：

```python
A, C, M = 1664525, 1013904223, 1 << 32

class LCG:
    def __init__(self, seed=0):
        self.state = seed & 0xFFFFFFFF

    def next(self):
        self.state = (A * self.state + C) & (M - 1)
        return self.state
```

参数是 Numerical Recipes 的经典取值，周期 2^32，够用。

`seed_from_text(s)` 用 FNV-1a 从字符串派生种子，于是
"同一个技能名永远拿到同一个随机数"。

固定输出（seed=0，前 8 个值，写在测试里作为回归基线）：

```
1013904223, 1196435762, 3519870697, 2868466484,
1649599747, 2670642822, 1476291629, 2748932008
```

用到 LCG 的地方：

- `ops/bench.py` — 合成 60 个技能时生成稳定的名字/正文/触发词
- `util/lcg.py:bucket_of` — 把 id 稳定映射到 0~N-1 的桶（负载分片）

### 3. 时间：只在遥测与缓存 TTL 里出现

`compile` / `render` 路径**完全不读时钟**。唯一的例外：

- `gateway/cache.py` 的 TTL 需要 `time.monotonic()`，但它只影响"命中还是重算"，
  不影响产出内容。
- `telemetry/events.py` 的事件带时间戳，但那是旁路日志，不参与编译。

编译产物里如果需要一个"生成时间"字段，用配置里的 `build.timestamp` 显式传入，
默认不加。宁可没有时间戳，也不要一个每次跑都变的字段。

### 4. 顺序：一切排序都显式写排序键

不依赖 `set` / `dict` 的迭代顺序。所有集合在输出前排序：

```python
# 技能：优先级数值小=优先，同优先级按 id 字典序
skills.sort(key=lambda s: (s.priority, s.id))

# 文件：按相对路径字典序
files.sort(key=lambda f: f.rel)

# 能力：按名字
caps.sort()
```

字典序遍历用 `sorted(d)` 而不是 `d.keys()`。

### 5. 目录扫描：显式栈 + 稳定顺序

`discovery/scanner.py` 不用 `os.walk`（它的顺序依赖文件系统），
用显式栈 + 每层 `sorted(os.listdir(...))`。

## 拒绝的替代方案

**加 `--deterministic` 开关** —— 让用户选。否决：如果非确定是默认，那 99% 的人
不会开这个开关，问题依然存在。确定必须是默认且唯一的行为。

**用 `PYTHONHASHSEED=0` 固定环境** —— 治标不治本，且我们控制不了用户怎么跑。

## 后果

**好处**

- `dist/CONTEXT.md` 可进版本库，diff 有意义。
- 293 个测试断言具体字符串，CI 从无抖动。
- 客户报障可以精确复现。

**代价**

- 不能用 `set` 做去重后直接迭代——必须转 `sorted()`。代码里多了些 `sorted()`，
  可读性略降，但这是必要的。
- 不能用 `uuid4()` 做 id，得自己设计 id 生成规则（用内容指纹）。
- 写测试时不能断言 `time` 相关字段。

## 验证

`tests/test_util.py`：
```python
def test_lcg_fixed_sequence(self):
    g = LCG(0)
    got = [g.next() for _ in range(8)]
    self.assertEqual(got, [1013904223, 1196435762, 3519870697, 2868466484,
                           1649599747, 2670642822, 1476291629, 2748932008])
```

`tests/test_render_compile.py`：
```python
def test_compile_is_deterministic(self):
    a = compile_workspace(...)
    b = compile_workspace(...)
    self.assertEqual(a.text, b.text)
```

## 备注

这条 ADR 是整个项目最"不显眼但最贵"的决策。它约束了每一行代码的写法，
包括我们下意识会写的 `hash(...)` 和 `set()`。但正是它让 `ctxport` 可以安全地
被放进 CI、被 diff、被测试。
