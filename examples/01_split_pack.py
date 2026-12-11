#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""示例 1：把一个技能拆成包，看它被切成了什么。

运行：python examples/01_split_pack.py
不依赖网络、不写盘，纯内存演示。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ctxport.pack import metrics, splitter  # noqa: E402

SKILL = """---
name: release
triggers: [发布, release, 上线]
priority: 70
---

# 发布流程

按稳定节奏把服务推上生产。

## 前置条件

- 主干构建全绿
- 变更单已审批

## 步骤

1. 打 tag
2. 生成变更说明
3. 灰度 5% 观察 30 分钟
4. 全量

## 回滚

回滚必须保留上一版镜像 72 小时。

## 示例

```bash
git tag -a v1.2.3 -m "release"
git push origin v1.2.3
```

## 历史变更

2025-11 引入灰度环节。
"""


def main() -> int:
    pack = splitter.split_skill("release", SKILL)
    print("包 %s · 入口 %s" % (pack.pack_id, pack.entry))
    print("指纹 %s" % pack.fingerprint)
    print("总计 %d 片段 · %d tokens · must 占比 %.0f%%"
          % (len(pack.fragments), pack.tokens,
             metrics.must_ratio(pack) * 100))
    print()
    print("%-16s %-10s %6s  %s" % ("ID", "KIND", "TOKENS", "HEADING"))
    for f in pack.ordered:
        print("%-16s %-10s %6d  %s" % (f.fid, f.kind, f.tokens, f.heading))

    print()
    print("validate:", pack.validate() or "通过")

    print()
    print("按预算切两堆（预算 60 tokens）：")
    keep, drop = __import__("ctxport.pack.model", fromlist=["x"]) \
        .token_budget_split(pack, 60)
    print("  保留：%s" % ", ".join(f.fid for f in keep))
    print("  丢弃：%s" % ", ".join(f.fid for f in drop))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
