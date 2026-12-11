#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""示例 5：算一笔懒装载的账。

运行：python examples/05_savings_math.py

这个脚本的目的不是「展示功能」，而是回答一个具体问题：
**把技能正文改成按需装载，上下文能省多少？**

给出的三个数字：
    索引态   — 所有技能只放「名字 + 一句话」
    全文态   — 所有技能正文全塞进去（最常见的朴素做法）
    按需     — 索引 + 只装被选中技能的关键片段

只有第三个数字明显小于第二个，才值得上这套东西。
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ctxport.pack import metrics, splitter  # noqa: E402


def make_skill(idx: int, sections: int = 6, chars: int = 400) -> str:
    body = ["# 技能 %d" % idx, "", "这是第 %d 个技能的简介。" % idx, ""]
    for s in range(sections):
        body.append("## 小节 %d" % s)
        body.append("")
        body.append("内容 " * chars)
        body.append("")
    return "\n".join(body)


def main() -> int:
    for n in (10, 50, 200):
        packs = [splitter.split_skill("s%d" % i, make_skill(i))
                 for i in range(n)]
        est = metrics.estimate_savings(packs, selected=1, budget=8000,
                                       detail="brief")
        print("%3d 个技能 · 索引态 %6d t · 全文态 %7d t · 按需 %6d t"
              % (n, est["index"], est["full"], est["on_demand"]))
        print("      相对全文态 %.1f%% · must 占比 %.0f%% · 单包预算 %d t"
              % (est["ratio_vs_full"] * 100, est["must_ratio"] * 100,
                 est["per_pack_budget"]))
        print()

    print("结论：技能越多、单包越大，按需装载的优势越明显；")
    print("     must 占比是天花板 —— 超过 90% 时按需几乎无效，")
    print("     所以要配合 splitter.rebalance() 把 must 压到 75% 以下。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
