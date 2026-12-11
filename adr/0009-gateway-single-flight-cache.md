# ADR-0009：网关单飞编译 + 指纹失效

- 状态：已接受
- 日期：2026-12-11
- 决策者：核心维护组

## 背景

`ctxport gateway` 把编译能力暴露成 HTTP 服务，多个 Agent 会话共享。
两种压力：

**重复编译** —— 20 个会话在 1 秒内请求同一个工作区，编译一次 ~100ms，
不做缓存就是 2 秒 CPU 白烧，且每个请求都要重新扫目录。

**缓存失效** —— 缓存了旧结果，用户改了 `ctxport.yaml` 或加了技能，
下次请求还返回旧的，用户以为工具坏了。

**缓存击穿** —— 缓存刚过期，10 个请求同时进来，全部 miss，10 次并发编译同一目标。

## 决策

**LRU + TTL 缓存，键是工作区指纹；同键并发请求做单飞（single-flight）。**

### 缓存键 = 工作区指纹

不做"配置变了清缓存"这种事件驱动，而是每次请求算指纹、拿指纹当键：

```python
def workspace_fingerprint(ws):
    parts = []
    for f in sorted(ws.files, key=lambda p: p.rel):
        # 只读文件头 2KB：够区分内容，又不至于把大文件全读一遍
        head = read_head(f.abspath, 2048)
        parts.append((f.rel, len(head), sha256_text(head)))
    return fold(["ws"] + [p[0] + ":" + p[2] for p in parts])
```

要点：

1. **只读头 2KB**。一个 500KB 的 SKILL.md，改尾部和改头部都是改，
   但读 2KB 已经是 99% 场景的充分证据，成本却低 250 倍。
   如果用户真的只改了尾部且尾部在 2KB 之后——指纹不变，缓存命中旧结果。
   这是**有意的取舍**，写在文档里。
2. **用 merkle 而非全量哈希**。`hashing.merkle(leaves)` 逐文件哈希再折叠，
   加一个新文件只改一条路径，便于将来做增量（虽然现在没做）。
3. **键里含配置**。`ctxport.yaml` 的规范化内容也进指纹，
   改预算就换键。
4. **键里含 query**。不同 query 是不同产物，必须分开缓存。

```python
key = "|".join([ws_fp, cfg_fp, query, cwd, mode])
```

### 单飞（single-flight）

```python
class CompileCache:
    def get_or_compute(self, key, compute):
        with self._lock:
            ent = self._get_live(key)
            if ent is not None:
                self.hits += 1
                return ent.value
            # 有人在算了？等它的结果
            ev = self._inflight.get(key)
            if ev is None:
                ev = threading.Event()
                self._inflight[key] = ev
                mine = True
            else:
                self.misses += 1
                mine = False
                self._coalesced += 1

        if not mine:
            ev.wait(timeout=self.wait_timeout)
            with self._lock:
                ent = self._get_live(key)
                if ent is not None:
                    return ent.value
            # 等待超时或对方失败，自己算一遍
            ...

        try:
            value = compute()
        finally:
            with self._lock:
                self._inflight.pop(key, None)
            ev.set()
        ...
```

关键点：

- `Event` 放在 `_inflight` 字典里，**先登记再释放锁**，避免登记竞态。
- 等待方 `wait(timeout)` 有超时，超时后自己算——避免第一个请求挂死拖累所有人。
- `finally` 里 `ev.set()` 保证失败也唤醒等待者（否则死等）。
- 用 `threading.Event` 不用 `Condition`：只需"一次性通知"，`Event` 语义更准确。

### TTL 与 pin

- `ttl`（默认 300s）—— 防止指纹计算本身的成本被无限放大。
- `pin(key)` —— 显式钉住某个键不被 LRU 淘汰。用于预热后的热路径。
- `CacheWarmer` —— 启动时后台线程预编译常见 query，避免首次请求慢。

LRU 淘汰在 `_get_live` 里顺手做：`OrderedDict.move_to_end` + 超容量 `popitem(last=False)`。

### 指纹缓存

算指纹要遍历文件，也不便宜。所以对 `workspace_fingerprint` 结果做一层
**按 mtime 的二级缓存**：

```python
def _cached_fingerprint(ws):
    sig = tuple(sorted((f.rel, f.mtime_ns, f.size) for f in ws.files))
    if sig == self._last_sig:
        return self._last_fp
    self._last_fp = workspace_fingerprint(ws)
    self._last_sig = sig
    return self._last_fp
```

mtime+size 都不变就复用指纹。这个快得多（`os.stat` 而已）。

## 拒绝的替代方案

**文件监听（watchdog）** —— 要第三方库（违反 ADR-0001），且 Windows 上
可靠性差。轮询指纹更简单可靠。

**每次请求全量重编译，不做缓存** —— 100ms 乘 20 并发，不可接受。

**Redis 外部缓存** —— 增加部署复杂度。单进程内存够用；真要多实例，
可以加一层共享缓存，但那是 P2。

**配置变更推送清缓存** —— 需要长连接，复杂度高。指纹天然解决了。

## 后果

**好处**

- 同工作区连续请求：命中缓存，~1ms 返回。
- 20 并发同键：1 次编译 + 19 次等待复用，CPU 降 95%。
- 改任何文件/配置自动失效，用户无感。

**代价**

- 只读头 2KB 意味着"改尾部大文件"可能不失效。文档标注了这个边界。
- 单飞等待有 5s 超时，极端慢编译下退化成串行。可调。

## 验证

`tests/test_gateway.py` 31 个用例：
- `test_cache_hit_second_time` — 第二次命中
- `test_cache_invalidated_by_file_change` — 改文件后失效
- `test_cache_invalidated_by_config_change` — 改配置后失效
- `test_single_flight_coalesces` — 10 线程并发只编译 1 次
- `test_lru_eviction` — 超容量淘汰最旧
- `test_pin_survives_lru` — pin 的不被淘汰
- `test_ttl_expiry` — TTL 过期后重算
