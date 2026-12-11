# 问题反馈

## 提交前请先跑这三条

```bash
python -m unittest discover -s tests -q
python -m ctxport doctor
python -m ctxport pack doctor
```

80% 的问题在 `doctor` 的输出里就能看出来。

## 报告 Bug 时请附上

1. `python -m ctxport version` 的输出
2. `python -m ctxport doctor --json` 的完整输出
3. 能复现的最小技能文件（`SKILL.md` 片段即可）
4. 期望行为 vs 实际行为

## 特别欢迎的反馈

- **决策看起来对但结果不对**：比如「must 占比 40%，但装载出去还是全文」。
  这类问题最有价值，因为它说明某个不变量被破坏了。
- **降级结果读不通**：降级后片段语义断裂（比如截到半句话），
  请贴出原文与降级结果。
- **引用解析异常**：请贴出原始行，`@pack:` 后面的中文标点最容易出问题。
