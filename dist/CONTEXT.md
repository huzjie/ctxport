# 上下文装载说明

- 版本: ctxport 1.0.0 (ctxport-1.0.0-r1)
- 工作区: `C:\Users\Administrator\WorkBuddy\2026-07-13-13-59-03\ai-daily-agent\ctxport`  工作目录: `.`
- 预算: 可用 16500 tokens，已用 286，余量 16214（策略 shrink-flex）
- 装载顺序: agents → skills → tools → files
- 技能: 2 个（0 个常驻）

> 读法：先看「规则」，再在「技能索引」里定位需要的技能并读取其正文，工具清单用于确认可用动作。索引条目不是已装载内容。


---

## 规则（AGENTS.md 继承链）

生效中的规则（后者覆盖前者）：

- `commit` = `conventional`
- `max_line` = `100`
- `style` = `spaces`

<!-- 来源: AGENTS.md -->
# 项目约定

- 缩进 4 空格，不许用 tab。
- 提交信息走 Conventional Commits。
- 所有对外接口必须打日志，不许 print。


---

## 技能索引（两阶段加载 · 第一阶段）

当前有 2 个技能可选。

以下是当前工作区可用的技能索引。**先判断要不要用，再按需读取正文**，不要把索引当成已装载的内容。

① `test-run` — 运行单元测试与集成测试，产出覆盖率报告。
   触发: 测试, test, 跑测试
   位置: skills/test-run/SKILL.md

② `deploy` — 把服务部署到测试环境；包含镜像构建、k8s 滚动更新与回滚。
   触发: 部署, deploy, 上线
   位置: skills/deploy/SKILL.md


---

## 可用工具

工具清单（`*` 表示必填；调用时不要漏掉必填参数）：

**filekit**

- `read_file` — 读取文件内容
   参数: *path:string, start?:integer
- `write_file` — 写入文件
   参数: *path:string, *content:string


