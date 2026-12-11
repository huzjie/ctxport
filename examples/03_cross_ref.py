#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""示例 3：跨包引用展开 + 环检测。

运行：python examples/03_cross_ref.py
演示三件真实会出问题的事：
  1. 依赖必须先装（拓扑序）
  2. 悬空引用要留痕，不能静默当没有
  3. 成环要截断，不能无限递归
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ctxport.pack import linker, loader, splitter  # noqa: E402

PACKS = {
    "release": """# 发布

上线前请先看 @pack:checklist。

## 步骤

1. 打 tag
2. 推送
""",
    "checklist": """# 上线检查单

逐项确认。

## 项目

- [ ] 备份已完成
- [ ] 变更单已批准
- [ ] 监控已就位

## 关联

构建细节见 @pack:build ，历史事故见 @pack:postmortem 。
""",
    "build": """# 构建

## 命令

```bash
make release
```
""",
}


def main() -> int:
    packs = {k: splitter.split_skill(k, v) for k, v in PACKS.items()}

    g = linker.LinkGraph().from_packs(packs.values())
    print("节点 %d · 边 %d" % (g.stats()["nodes"], g.stats()["edges"]))
    print("拓扑序（依赖在前）：" + " → ".join(g.topo_order()))
    print("悬空引用：" + (", ".join(g.dangling()) or "无"))
    print()

    ld = loader.Loader(packs=packs)
    r = ld.load("release", budget=1000)
    print("装载 release 后正文：")
    print("-" * 60)
    print(r.text)
    print("-" * 60)
    print("未解析引用：%s" % (r.unresolved or "无（postmortem 已按悬空处理）"))

    print()
    print("== 环检测 ==")
    g2 = linker.LinkGraph()
    g2.from_packs([
        splitter.split_skill("a", "# A\n\n见 @pack:b\n"),
        splitter.split_skill("b", "# B\n\n见 @pack:a\n"),
    ])
    print("检出环：%s" % g2.find_cycles())
    try:
        g2.assert_acyclic()
    except linker.CycleError as exc:
        print("拦截成功：%s" % exc)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
