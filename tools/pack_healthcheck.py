#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工作区体检工具：一次性跑完 pack 相关的全部检查并给出修复建议。

与 `ctxport pack doctor` 的区别：
    doctor 是给人看的（彩色、精简）
    这个脚本是给 CI 与批量运维用的（结构化、可写报告、零依赖输出）

用法：
    python tools/pack_healthcheck.py [--root .] [--json] [--report out.json]
退出码：0 健康 / 1 有警告 / 2 有失败。
"""

from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from ctxport.discovery import workspace as ws_mod          # noqa: E402
from ctxport.pack import integrity as ig                  # noqa: E402
from ctxport.pack import linker, metrics, resolver, splitter  # noqa: E402
from ctxport.pack import manifest as mf                   # noqa: E402


def build_packs(root: str):
    ws = ws_mod.build(root)
    packs = []
    for s in ws.skills:
        try:
            packs.append(splitter.split_skill(s.id, s.body))
        except Exception:                                  # noqa: BLE001
            continue
    return packs


def check(root: str) -> dict:
    packs = build_packs(root)
    by_id = {p.pack_id: p for p in packs}
    items = []

    def add(name, status, detail, fix=""):
        items.append({"check": name, "status": status, "detail": detail,
                      "fix": fix})

    add("skills", "OK" if packs else "FAIL",
        "%d 个技能可切分" % len(packs),
        "确认工作区里有 SKILL.md" if not packs else "")

    # 空包 / 单片段包
    single = [p.pack_id for p in packs if len(p.fragments) == 1]
    add("granularity", "OK" if not single else "WARN",
        "%d 个包只有 1 个片段（无法按需装载）" % len(single),
        "用 `## 小节标题` 分节：%s" % ", ".join(single[:5]) if single else "")

    # must 占比：看「有懒装载价值的中位」而不是全体中位。
    # 只有 2 片段的迷你包天然 must 占比高，但它们的绝对体积小到无所谓，
    # 把它们算进中位数只会制造噪音（第一版就因此误报）。
    multi = [p for p in packs if len(p.fragments) >= 4]
    if multi:
        ratios = sorted(metrics.must_ratio(p) for p in multi)
        median = ratios[len(ratios) // 2]
        fat = [(p.pack_id, metrics.must_ratio(p)) for p in multi
               if metrics.must_ratio(p) > 0.9]
        add("must_ratio", "OK" if not fat else "WARN",
            "多片段包 must 占比中位 %.0f%%（%d 个包）"
            % (median * 100, len(multi)),
            "跑 `ctxport pack build --rebalance` 或把非必要章节改成 reference 类标题"
            if fat else "")
    else:
        add("must_ratio", "OK",
            "没有 ≥4 片段的包，无法评估懒装载收益（示例库规模）", "")

    # 引用图
    g = linker.LinkGraph().from_packs(packs)
    add("cycles", "OK" if not g.find_cycles() else "FAIL",
        "无环" if not g.find_cycles() else "成环 %d 处" % len(g.find_cycles()),
        "拆掉循环引用，把共用部分抽成独立包" if g.find_cycles() else "")
    dangling = g.dangling()
    add("dangling", "OK" if not dangling else "WARN",
        "无悬空引用" if not dangling else "悬空 %d 个" % len(dangling),
        "补建这些包或改掉引用：%s" % ", ".join(dangling[:5])
        if dangling else "")

    # 别名
    table = resolver.AliasTable().from_packs(packs)
    coll = table.collisions()
    add("aliases", "OK" if not coll else "WARN",
        "无冲突" if not coll else "冲突 %d 组" % len(coll),
        "给冲突别名补精确前缀" if coll else "")

    # 清单
    mfile = mf.ManifestFile(os.path.join(root, "data"))
    m = mfile.load()
    add("manifest", "OK" if len(m) else "WARN",
        "清单 %d 个包" % len(m),
        "首次使用需跑 `ctxport pack build`" if not len(m) else "")
    bad_entries = mf.validate_entries(m.entries)
    add("manifest.entries", "OK" if not bad_entries else "FAIL",
        "字段合法" if not bad_entries else "; ".join(bad_entries[:2]),
        "重建清单" if bad_entries else "")

    # 收益预估
    est = metrics.estimate_savings(packs, selected=1, budget=8000)
    worth = float(est["ratio_vs_full"]) < 0.6
    add("savings", "OK" if worth else "WARN",
        "按需装载为全文态的 %.1f%%" % (float(est["ratio_vs_full"]) * 100),
        "收益不明显：检查 must_ratio 与片段粒度" if not worth else "")

    levels = [i["status"] for i in items]
    worst = "FAIL" if "FAIL" in levels else ("WARN" if "WARN" in levels
                                            else "OK")
    return {
        "ok": worst == "OK",
        "worst": worst,
        "items": items,
        "fingerprint_root": ig.merkle_root(
            p.fingerprint for p in packs),
        "savings": est,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="上下文包工作区体检")
    ap.add_argument("--root", default=".")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--report", default="")
    args = ap.parse_args(argv)

    result = check(args.root)
    if args.report:
        with open(args.report, "w", encoding="utf-8", newline="\n") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
            f.write("\n")
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        sym = {"OK": "[ OK ]", "WARN": "[WARN]", "FAIL": "[FAIL]"}
        for it in result["items"]:
            print("%s %-18s %s" % (sym[it["status"]], it["check"],
                                   it["detail"]))
            if it["fix"]:
                print("         → %s" % it["fix"])
        print()
        print("结论：%s" % result["worst"])

    return 0 if result["worst"] == "OK" else (
        1 if result["worst"] == "WARN" else 2)


if __name__ == "__main__":
    raise SystemExit(main())
