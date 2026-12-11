#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""示例 2：预算感知装载 —— 同一个包在不同预算下的降级阶梯。

运行：python examples/02_budget_load.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ctxport.pack import loader, splitter  # noqa: E402

SKILL = """# 数据迁移

把旧库迁到新库。

## 前置条件

迁移前必须完成全量备份，并且验证备份可恢复。

## 步骤

1. 停写
2. 全量导出
3. 导入新库
4. 校验行数与校验和
5. 切读流量
6. 观察 24 小时后再切写

## 校验细节

行数、主键集合、金额汇总三项都要比。
任何一项不一致就回滚，不要试图「只修差异行」。

## 示例

```bash
pg_dump -Fc olddb > old.dump
pg_restore -d newdb old.dump
```

## 常见问题

- 序列值不同步：迁移后必须 RESET 序列
- 时区丢失：导出时显式指定 UTC
"""


def dump(pack, budget, label):
    ld = loader.Loader(packs={"migrate": pack})
    r = ld.load("migrate", budget=budget)
    print("── %s（预算 %s）→ 实际 %d tokens%s"
          % (label, budget, r.tokens, " · 已降级" if r.degraded else ""))
    for f in r.fragments:
        mark = {"full": "全文", "head": "摘要", "index": "坐标"}[f.mode]
        print("   [%-4s] %-14s %4d t" % (mark, f.fid, f.tokens))
    if r.dropped:
        print("   未装载：%s" % ", ".join(r.dropped))
    print()


def main() -> int:
    pack = splitter.split_skill("migrate", SKILL)
    print("包总大小 %d tokens，%d 个片段\n"
          % (pack.tokens, len(pack.fragments)))
    print("注意：预算很小时实际消耗会**超过预算**，这是设计如此 ——")
    print("      must 片段（前置条件、步骤）承载安全约束，")
    print("      宁可超预算也不能丢；能压的只有其余片段。\n")
    for budget, label in [(None, "无预算限制"), (200, "宽松"),
                          (80, "中等"), (40, "紧张"), (10, "极限")]:
        dump(pack, budget, label)

    print("降级记录（最后一次）：")
    ld = loader.Loader(packs={"migrate": pack})
    r = ld.load("migrate", budget=40)
    for note in r.notes:
        print("  · " + note)
    print()
    print("可以看到：预算从 40 降到 10，must 部分一点没少，")
    print("可变部分从「摘要」进一步压到「摘要」，总消耗稳定在 must 上限附近。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
