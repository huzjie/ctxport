---
name: logs-that-answer
description: 让日志能回答问题：结构化字段、采样、关联 id、成本控制。
triggers: [日志设计, 打点, log, 可观测, 排障]
keywords: [structured-logging, trace-id, sampling, cardinality]
priority: 65
provides: [logging_design]
---

# 能回答问题的日志

排障时最痛苦的场景不是"没有日志"，而是"日志有一堆，但回答不了这个问题"。前者可以加，后者要重构。

判断标准很直白：**给你一条报障信息（用户 ID + 大概时间），你能在 5 分钟内从日志里还原出发生了什么吗？** 不能就是日志设计有问题。

## 前置条件

- 日志已集中（ELK / Loki / 云日志服务），能全文检索
- 知道日志的日增量与存储成本
- 知道哪些字段需要被当作维度查询

## 三条硬规则

### 1. 日志是给机器查的，不是给人读的

```
# 错误：只能人读
2026-12-11 14:02:31 ERROR 处理订单失败

# 正确：可结构化检索
2026-12-11T14:02:31.123Z ERROR order.process_failed
  order_id=ORD-88213 user_id=U-4412 amount=1299.00
  reason=payment_timeout elapsed_ms=30012
  trace_id=7f3a...c21
```

区别在于：后者可以 `order_id="ORD-88213"` 精确检索，前者只能 `grep 处理订单失败`，
而一旦错误文案改了一个字，历史检索全断。

**错误文案是产品，事件名是 API。** 事件名一旦发布不要改。

### 2. 每条日志必须能关联到一次请求

没有 `trace_id` 的日志在微服务架构里几乎无法用 —— 你不知道这条错误属于哪个用户、哪次请求、上游是哪里。

实现上不要在业务代码里手动传 trace_id。必须在框架层注入：

```python
import contextvars

_trace = contextvars.ContextVar("trace_id", default="")

def log(event: str, **fields):
    fields.setdefault("trace_id", _trace.get())
    print(json.dumps({"ts": now_iso(), "event": event, **fields},
                     ensure_ascii=False))
```

用 `contextvars` 而不是 `threading.local`：异步框架（asyncio、FastAPI）里
线程会被复用，`threading.local` 会串号。

### 3. 高基数维度不能当索引字段

```
# 危险：user_id 有 100 万个不同值
{"user_id": "U-4412", ...}
```

如果日志系统按字段建索引，高基数字段会导致索引爆炸、查询变慢、成本飙涨。

处理方式分两种：

- **需要精确查某个用户的**：把该字段保留在消息体里，用全文检索，不建字段索引
- **需要按维度聚合的**（错误类型、接口名、状态码）：这些基数低，可以建索引

判断线大约是：唯一值数量 < 1 万可以建索引，> 10 万绝对不要。

## 日志级别怎么用

| 级别 | 什么时候用 | 生产环境占比 |
| --- | --- | --- |
| ERROR | 需要人介入的失败 | < 0.1% |
| WARN | 可自动恢复，但值得关注 | < 1% |
| INFO | 关键业务节点（请求开始/结束、状态变更） | 10~30% |
| DEBUG | 排障细节，默认关闭 | 0（按需开） |

最常见的错误是**把可恢复的情况记成 ERROR**。结果 ERROR 日志每天几万条，
真正的问题淹没在里面，告警也变成噪音。

判据：**这条日志如果整夜无人处理，会出事吗？** 不会就是 WARN 或 INFO。

## 采样策略

流量大时不能全量记录。但**不能随机采样**：

```python
# 错误：随机丢日志，出问题的请求可能恰好被丢掉
if random.random() < 0.1:
    log(...)
```

正确做法**按请求整体采样**：用 `trace_id` 的哈希决定这个请求记不记：

```python
def sampled(trace_id: str, rate: float = 0.1) -> bool:
    h = int(trace_id[:8], 16)
    return (h % 1000) < rate * 1000
```

这样要嘛一次请求的所有日志都有，要嘛都没有。随机逐条丢会导致
"只看到前半段"这种比看不到更糟的情况。

另有一条永远不采样：**ERROR 必须 100% 记录**。

## 日志里不该有什么

- **密码、token、身份证、银行卡**：脱敏或干脆不记。这是合规红线
- **完整请求体**：可能几百 KB，且含敏感信息。记字段名与长度即可
- **可变对象的 repr**：`<obj at 0x7f3a>` 这种完全没用
- **大量重复的循环日志**：循环里每条都打，一次请求打 10 万条

## 排错检查单

- [ ] 每条日志都能追到 `trace_id`
- [ ] 错误文案是稳定的事件名，不是自然语言
- [ ] 关键实体 id（order_id、user_id）在消息体里
- [ ] 高基数字段没建索引
- [ ] ERROR 级日志的数量级符合预期（不该每天上万条）
- [ ] 敏感字段已脱敏
- [ ] 采样按请求整体进行，不是逐条随机

## 示例

```python
import json, time, uuid, contextvars

_trace = contextvars.ContextVar("trace_id", default="")

class JsonLog:
    def __init__(self, service: str, level: str = "INFO"):
        self.service = service
        self.level = level.upper()

    def emit(self, event: str, **fields):
        if self.level == "DEBUG" and not fields.pop("_debug", False):
            return
        rec = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
                  + ".%03dZ" % (int(time.time() * 1000) % 1000),
            "level": self.level,
            "service": self.service,
            "event": event,
            "trace_id": _trace.get() or str(uuid.uuid4()),
        }
        rec.update(fields)
        print(json.dumps(rec, ensure_ascii=False, sort_keys=True))
```

`sort_keys=True` 是为了日志本身也可比对 —— 同一事件两次输出的字段顺序一致，
方便 diff 与快照测试。

## 常见问题

- **日志量太大**：先看是不是在循环里打点，再看 INFO 是否记录过细（如每条 SQL）
- **检索不到**：检查是不是日志被截断了（有些采集端限 4KB）
- **trace_id 串号**：异步框架里用了 `threading.local`，换成 `contextvars`
- **告警疲劳**：ERROR 里混了太多可恢复情况，逐条重新定级
