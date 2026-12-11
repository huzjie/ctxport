# 更新记录

格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [1.0.0] - 2026-12-11

### 新增 —— 上下文包子系统（`ctxport/pack/`）

把技能正文切成可独立装载的片段，按预算选择性装载，
并用内容寻址存储管理版本。

- `model.py` —— `Pack` / `Fragment` / `WorkspaceManifest` 数据结构与不变量。
  包不可变、可序列化到纯 JSON、不存绝对路径、fragment id 由标题而非行号决定
- `splitter.py` —— 按二级标题切分 + 片段类型（kind）正向分类
  + `strip_frontmatter()` + `rebalance()` 压 must 占比
- `integrity.py` —— 规范化序列化（`sort_keys` + 紧凑分隔符 + 无尾随换行）、
  信封（magic + 压缩标志 + 原始长度 + CRC32）、SHA-256 地址、默克尔根
- `store.py` —— 内容寻址存储（CAS），原子写入（tmp + rename）、
  幂等写入、读时校验、两级分片目录
- `manifest.py` —— 清单文件读写（原子替换）、条目校验、差异对比
- `refs.py` —— `@pack:name#frag` 引用语法状态机，支持转义、行内代码跳过、
  中文标点终止、精确行列号报错
- `resolver.py` —— 别名表，歧义时**报错**而不是取第一个
- `linker.py` —— 跨包引用图：拓扑排序（被依赖者在前）、环检测、
  依赖闭包（带深度上限）、悬空引用检测
- `loader.py` —— 选择性装载 + 三档降级（全文 → 摘要 → 坐标）+ 引用展开
- `gc.py` —— 可达性分析 + 回收计划，默认 dry-run、7 天宽限期
- `metrics.py` —— 装载收益度量（索引态 / 全文态 / 按需 三基准对比）

### 新增 —— CLI

- `ctxport pack build` —— 切分并写入 CAS + 清单，支持 `--rebalance` / `--dry-run`
- `ctxport pack list` / `show` —— 查看包结构
- `ctxport pack load` —— 按预算装载，支持 `--fragment` / `--depth` / `--meta`
- `ctxport pack explain` —— 逐片段解释「为什么装了 / 没装」
- `ctxport pack doctor` —— 8 项健康体检
- `ctxport pack graph` —— 引用图：拓扑序、悬空、环
- `ctxport pack savings` —— 懒装载收益估算
- `ctxport pack verify` —— CAS 完整性校验
- `ctxport pack gc` —— 回收（默认 dry-run）

### 新增 —— 工具脚本（`tools/`）

- `pack_healthcheck.py` —— 工作区体检 + 修复建议，可输出 JSON 报告
- `ref_audit.py` —— 引用审计：悬空 / 片段不存在 / 依赖过深 / 孤立包
- `lint_skills.py` —— SKILL.md 写作检查
- `batch_load.py` —— 批量装载演练，验证拼接顺序
- `pack_diff.py` —— 包变更对比（可对 git revision）

### 新增 —— 示例（`examples/`）

- `01_split_pack.py` —— 看一个技能被切成什么
- `02_budget_load.py` —— 五档预算的降级阶梯
- `03_cross_ref.py` —— 跨包展开 + 环检测
- `04_store_and_gc.py` —— CAS 落盘、bit-rot 检测、回收
- `05_savings_math.py` —— 算一笔懒装载的账

### 新增 —— 文档

- `docs/guides/context-packs.md` —— 设计说明与 8 个踩坑记录
- `docs/guides/pack-usage.md` —— 命令用法与 FAQ
- `docs/guides/operations.md` —— 运维速查（现象 → 原因 → 处理）
- `adr/0012` ~ `adr/0017` —— 6 条新架构决策记录

### 新增 —— 部署

- `deploy/Dockerfile` —— slim 基础镜像、非 root、健康检查
- `deploy/k8s/` —— Deployment + Service + Ingress + HPA
- `deploy/helm/` —— 完整 chart（values 直接映射配置）
- `deploy/systemd/` —— 加固后的 unit（`ProtectSystem` / `MemoryMax` / 空 capability 集）
- `deploy/nginx/` —— TLS 终止 + 限流 + 请求体上限

### 新增 —— 技能样例

7 个真实可用的技能：`deploy`、`test-run`、`env-parity`、
`incident-postmortem`、`sql-index-review`、`prompt-cache-design`、
`logs-that-answer`。

### 修复 —— 开发过程中发现的 8 个真实缺陷

1. **未剥 frontmatter** —— must 占比从 61% 虚高到 85%，懒装载收益消失。
   且未闭合的 `---` 会把整篇正文当 frontmatter 吞掉
2. **预算切两堆 = 整段丢弃** —— 预算 20 时把「回滚必须确认上一版可用」
   整段丢了。改成三档降级 + `MIN_TAIL` 保底
3. **`_heads` 短文本「不降级」** —— 与「必须压到 N token」混淆，
   导致 16 token 的正文原样返回、仍装不下、最终被丢。降级逻辑形同虚设
4. **降级目标 off-by-one** —— 压缩结果总比目标多 1 token，外层判断
   永远不通过。需留 1 token 给结尾 `…`
5. **`rebalance` 改 kind 未重算指纹** —— `validate()` 立刻报错，
   而 CAS 会用旧地址存新内容
6. **`shard` 用 `os.path.join`** —— Windows 写反斜杠，跨平台比对全失败。
   改为固定 `/`，且只存前缀不存完整路径
7. **引用终止符漏中文标点** —— `@pack:checklist。` 被解析成 `checklist。`。
   注意英文 `.` 不能加（版本号要用）
8. **建图时「被引用」被当成「已定义」** —— 悬空引用、自环全都查不出来，
   恒为空集。且拓扑序把入度算成了出度，`a→b→c` 输出成 `a,b,c`
9. **`put_bytes` 裸字节写盘** —— `get_bytes(verify=True)` 拿到信封而非内容，
   校验恒失败
10. **别名自动生成失效** —— 从 `pack_id` 而非 `meta["source"]` 推层级，
   单段名字生不出别名；改为取直接父目录 + kebab 后缀

### 变更

- `agent.py` 无需改动即可发布本项目（清单驱动，读 `projects/ctxport/project.json`）

### 统计

- 149 文件 · 91 个 Python 模块 · 15 369 行
- 405 条单元测试（新增 112 条覆盖 pack 子系统）
- 21 项环境自检 + 8 项包体检，全绿
- 5 个可跑示例，全过
- 18 条 ADR
- 零第三方依赖
