#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""引用审计：找出所有跨包引用的健康度。

给「文档越写越大、引用越写越乱」的仓库用。输出四类问题：
    悬空     —— 引用了不存在的包
    指向不存在片段 —— 包在但片段 id 错了
    深链     —— 依赖深度 > 阈值，装载成本不可控
    孤立     —— 没有任何包引用它，可能是死包

用法：
    python tools/ref_audit.py [--root .] [--max-depth 4] [--json]
"""

from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from ctxport.discovery import workspace as ws_mod      # noqa: E402
from ctxport.pack import linker, refs as refs_mod, splitter  # noqa: E402


def audit(root: str, max_depth: int = 4) -> dict:
    ws = ws_mod.build(root)
    packs = {}
    for s in ws.skills:
        try:
            packs[s.id] = splitter.split_skill(s.id, s.body)
        except Exception:                                  # noqa: BLE001
            continue

    known_frags = {pid: {f.fid for f in p.fragments}
                   for pid, p in packs.items()}
    dangling = []
    bad_frag = []
    parse_errors = []
    all_refs = 0

    for pid, p in packs.items():
        for frag in p.fragments:
            try:
                found = refs_mod.parse_body(frag.body)
            except refs_mod.RefError as exc:
                parse_errors.append({"pack": pid, "fragment": frag.fid,
                                     "error": str(exc)})
                continue
            for r in found:
                all_refs += 1
                if r.pack not in packs:
                    dangling.append({"from": pid, "fragment": frag.fid,
                                     "target": r.pack, "raw": r.raw,
                                     "line": r.line})
                elif r.fragment and r.fragment not in known_frags[r.pack]:
                    bad_frag.append({"from": pid, "fragment": frag.fid,
                                     "target": r.target, "raw": r.raw,
                                     "line": r.line})

    g = linker.LinkGraph().from_packs(packs.values())
    deep = []
    for pid in packs:
        cl = g.closure(pid, max_depth=max_depth + 1)
        if len(cl) > max_depth:
            deep.append({"pack": pid, "closure": len(cl)})

    referenced = {d for _s, d in g.edges()}
    orphans = sorted(set(packs) - referenced)

    return {
        "packs": len(packs),
        "refs": all_refs,
        "dangling": dangling,
        "bad_fragment": bad_frag,
        "parse_errors": parse_errors,
        "too_deep": deep,
        "orphans": orphans,
        "cycles": [c for c in g.find_cycles(limit=5)],
        "ok": not (dangling or bad_frag or parse_errors or g.find_cycles()),
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="跨包引用审计")
    ap.add_argument("--root", default=".")
    ap.add_argument("--max-depth", type=int, default=4)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    r = audit(args.root, args.max_depth)
    if args.json:
        print(json.dumps(r, ensure_ascii=False, indent=2))
    else:
        print("包 %d 个 · 引用 %d 条" % (r["packs"], r["refs"]))
        print()
        for key, label in [("dangling", "悬空引用"),
                           ("bad_fragment", "指向不存在片段"),
                           ("parse_errors", "解析失败"),
                           ("too_deep", "依赖过深"),
                           ("orphans", "孤立包")]:
            items = r[key]
            print("%s：%d 项" % (label, len(items)))
            for it in items[:10]:
                if isinstance(it, dict):
                    print("   %s" % json.dumps(it, ensure_ascii=False))
                else:
                    print("   %s" % it)
        if r["cycles"]:
            print("环：%d 处" % len(r["cycles"]))
            for c in r["cycles"]:
                print("   " + " → ".join(c))
        print()
        print("结论：%s" % ("通过" if r["ok"] else "有问题"))
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
