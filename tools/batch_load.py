#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量装载演练：模拟模型连续请求多个技能时的上下文演化。

用途：回答"如果模型今天要看 5 个技能，上下文会长成什么样"。
比单个 load 更接近真实使用。

用法：
    python tools/batch_load.py --packs postmortem,sql,cache --budget 6000
    python tools/batch_load.py --all --budget 12000 --json
"""

from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from ctxport.discovery import workspace as ws_mod      # noqa: E402
from ctxport.pack import loader, resolver, splitter    # noqa: E402


def load_all(root: str):
    w = ws_mod.build(root)
    packs = {}
    for s in w.skills:
        try:
            packs[s.id] = splitter.split_skill(
                s.id, s.body,
                meta={"source": s.rel_path})
        except Exception:                              # noqa: BLE001
            continue
    return packs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="批量装载演练")
    ap.add_argument("--root", default=".")
    ap.add_argument("--packs", default="", help="逗号分隔，空表示全部")
    ap.add_argument("--all", action="store_true", help="装载全部包")
    ap.add_argument("--budget", type=int, default=8000, help="单包预算")
    ap.add_argument("--order", default="kebab",
                    choices=["kebab", "alpha", "size"], help="拼接顺序策略")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    packs = load_all(args.root)
    if not packs:
        print("没有可用的包", file=sys.stderr)
        return 1

    names = list(packs) if (args.all or not args.packs) else \
        [s.strip() for s in args.packs.split(",") if s.strip()]
    table = resolver.AliasTable().from_packs(packs.values())

    resolved = []
    for n in names:
        try:
            resolved.append(table.resolve(n))
        except resolver.AliasError as exc:
            print("跳过 %r：%s" % (n, exc), file=sys.stderr)

    # 拼接顺序是缓存命中的前提：同一集合必须总是产出同一段前缀。
    if args.order == "alpha":
        resolved = sorted(resolved)
    elif args.order == "size":
        resolved = sorted(resolved, key=lambda p: packs[p].tokens)
    else:
        resolved = sorted(resolved)

    ld = loader.Loader(packs=packs)
    results = ld.load_many(resolved, total_budget=args.budget)

    rows = []
    for pid, res in zip(resolved, results):
        rows.append({
            "pack": pid,
            "tokens": res.tokens,
            "frags": len(res.fragments),
            "degraded": res.degraded,
            "dropped": res.dropped,
            "unresolved": res.unresolved,
        })

    total = sum(r["tokens"] for r in rows)
    payload = {
        "packs": len(rows),
        "budget": args.budget,
        "total_tokens": total,
        "over_budget": total > args.budget,
        "degraded": sum(1 for r in rows if r["degraded"]),
        "rows": rows,
        "order": resolved,
    }

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print("装载 %d 个包 · 预算 %d · 实际 %d tokens%s"
          % (len(rows), args.budget, total,
             "  ⚠️ 超预算（must 片段按设计可超）" if payload["over_budget"] else ""))
    print()
    print("%-28s %7s %5s %6s  %s" % ("PACK", "TOKENS", "FRAGS", "降级", "未装片段"))
    for r in rows:
        print("%-28s %7d %5d %6s  %s"
              % (r["pack"], r["tokens"], r["frags"],
                 "是" if r["degraded"] else "否",
                 ", ".join(r["dropped"]) or "-"))
    print()
    print("拼接顺序（固定后缓存才能命中）：")
    print("  " + " → ".join(resolved))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
