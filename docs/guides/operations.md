# 运维速查

出问题时的第一反应清单。不用读设计文档，按现象查。

## 一分钟诊断

```bash
python -m ctxport doctor                  # 环境 + 工作区（21 项）
python -m ctxport pack doctor             # 包健康（8 项）
python tools/pack_healthcheck.py          # 体检 + 修复建议
python tools/lint_skills.py               # 技能写作问题
```

四条都绿还没解决，再往下看。

---

## 现象 → 原因 → 处理

### 编译出来的上下文比预期大很多

| 可能原因 | 怎么确认 | 处理 |
| --- | --- | --- |
| 技能全塞进正文（mode=body） | `ctxport config` 看 `skills.mode` | 改成 `index` |
| 降级没生效 | `ctxport budget` 看降级记录 | 检查 `budget.strategy` 是否为 `static` |
| 工具定义过详细 | `ctxport tools` 看 `detail` | 改 `brief` 或 `name_only` |

### `pack load` 装出来的 token 超过预算

**这是设计如此，不是 bug。** `must` 片段（安全约束、前置条件）不允许因预算被丢。

确认方式：

```bash
python -m ctxport pack explain <name> --budget <N>
```

看到 `必须片段（无条件装载）` 就对了。想知道超了多少：加 `--meta`。

要真正压下来只有两条路：
1. `ctxport pack build --rebalance` —— 把过多 must 降级
2. 改技能正文，把非约束性内容从 `## 步骤` 挪到 `## 参考步骤`

### 某个技能永远选不中

```bash
python tools/lint_skills.py --path skills/xxx/SKILL.md
```

九成是 `triggers` 缺失或写的是完整句子。`triggers` 要写成**词**：

```yaml
# 错误
triggers: ["当用户想要部署服务的时候"]
# 正确
triggers: [部署, deploy, 上线]
```

### `pack doctor` 报 `drift`

源码改了但没重建：

```bash
python -m ctxport pack build --rebalance
```

一直报同一个包且重建无效 → 检查文件权限，或 `pack show <name> --body`
核对实际读到的内容。

### `pack doctor` 报 `dangling`

引用了不存在的包。看 `pack graph` 的输出确认是哪个引用：

```
悬空引用：postmortem
```

两种处理：补建这个包，或改掉引用（`tools/ref_audit.py` 会给出精确的行号）。

### `pack doctor` 报 `aliases` 冲突

一个别名指向多个包。`doctor` 会列出候选：

```
冲突：cache→prompt-cache-design,cachetools
```

改用一个更精确的别名，或直接用完整 pack_id。

### 引用解析成奇怪的名字

中文标点问题。`见 @pack:checklist。` 曾经会被解析成 `checklist。`。

现在已修（见 `adr/0016`），但如果遇到类似情况：

```bash
python -c "from ctxport.pack import refs; print(refs.parse_body('你的那行文本'))"
```

会精确打印被解析出的 pack/fragment/行列号。

### CAS 损坏

```bash
python -m ctxport pack verify
```

```
✓ 校验 128 个对象 · 损坏 0        # 正常
✗ 校验 128 个对象 · 损坏 1        # 有坏对象
   损坏：a1b2c3d4e5f6
```

处理：删掉损坏对象后重建。

```bash
python -m ctxport pack gc --grace-days 0        # 先看会删什么
python -m ctxport pack gc --grace-days 0 --apply
python -m ctxport pack build --rebalance
```

### 磁盘占用持续增长

```bash
python -m ctxport pack gc                       # dry-run 看能释放多少
python -m ctxport pack gc --apply               # 真正删（保留 7 天宽限）
```

想更激进：`--grace-days 1`。**不建议 0**，除非是 CI 一次性工作区 ——
`build` 先写 CAS 后写清单，中间的空窗期对象会被误删。

### 网关起不来 / 端口占用

```bash
python -m ctxport gateway --port 8788           # 换端口
```

生产环境查：

```bash
systemctl status ctxport
journalctl -u ctxport -n 100 --no-pager
```

### 编译结果两次不一样

这是必须修的 bug。项目硬约束是「runtime 以下不许 import time/random」。

排查：

```bash
python -m ctxport compile --stdout > a.md && python -m ctxport compile --stdout > b.md
diff a.md b.md
```

有 diff 说明某处引入了不确定性。常见点：字典遍历顺序（应 `sort_keys`）、
`id()`、内存地址、文件扫描顺序（应排序）。

---

## 常规巡检（建议每周）

```bash
# 1. 健康度
python tools/pack_healthcheck.py --report /tmp/health-$(date +%F).json

# 2. 引用审计
python tools/ref_audit.py

# 3. 完整性
python -m ctxport pack verify

# 4. 收益趋势（记下来对比）
python -m ctxport pack savings

# 5. 回收
python -m ctxport pack gc --apply
```

第 4 条要记历史值。`savings` 从"相对全文态 10%"涨到 60%，
说明技能写法变了（must 比例上升），该做一次 `--rebalance` 了。

---

## 紧急回滚

CAS 是内容寻址的，所以"回滚"只是把清单指回旧地址：

```bash
# 找到上一个版本的清单（git 里）
git -C . log --oneline -- data/packs.json
git -C . checkout <commit> -- data/packs.json data/packs/
```

不需要重新构建 —— 旧对象还在 CAS 里（只要没跑过 `gc --apply`）。
这也是为什么 GC 要保守：它销毁的正是你的回滚能力。
