#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""包变更历史：对比两个版本的包，输出「哪一节变了」。

用途：审阅技能改动时不想读全文，只看真正变化的部分。

    python tools/pack_diff.py --pack postmortem --rev-a data/packs.json
    python tools/pack_diff.py --pack postmortem --against-git HEAD~1

实现上比较的是 fragment 级 digest，所以「只改了个错别字」和
「整节重写」能被区分开 —— 前者一个片段变化，后者多个。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from ctxport.discovery import workspace as ws_mod      # noqa: E402
from ctxport.pack import splitter                       # noqa: E402


def build_pack_map(root: str):
    w = ws_mod.build(root)
    out = {}
    for s in w.skills:
        try:
            out[s.id] = splitter.split_skill(s.id, s.body,
                                             meta={"source": s.rel_path})
        except Exception:                              # noqa: BLE001
            continue
    return out


def diff_pack(old, new) -> dict:
    """比较两个 Pack，返回片段级差异。"""
    o = {f.fid: f for f in old.ordered}
    n = {f.fid: f for f in new.ordered}
    added = sorted(set(n) - set(o))
    removed = sorted(set(o) - set(n))
    changed = sorted(k for k in set(o) & set(n)
                     if o[k].digest != n[k].digest)
    same = sorted(k for k in set(o) & set(n) if o[k].digest == n[k].digest)
    return {
        "added": [{"id": k, "tokens": n[k].tokens} for k in added],
        "removed": [{"id": k, "tokens": o[k].tokens} for k in removed],
        "changed": [{"id": k, "before": o[k].tokens, "after": n[k].tokens}
                    for k in changed],
        "unchanged": same,
        "tokens": {"before": old.tokens, "after": new.tokens,
                   "delta": new.tokens - old.tokens},
    }


def load_pack_from_git(root: str, rev: str, path: str):
    """从 git 历史里取某次提交的 SKILL.md 并切分。"""
    try:
        raw = subprocess.run(
            ["git", "-C", root, "show", "%s:%s" % (rev, path)],
            capture_output=True, check=True)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    body = raw.stdout.decode("utf-8", errors="replace")
    name = os.path.basename(os.path.dirname(path)) or "pack"
    try:
        return splitter.split_skill(name, body)
    except Exception:                                  # noqa: BLE001
        return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="包变更对比")
    ap.add_argument("--root", default=".")
    ap.add_argument("--pack", required=True, help="包名（等于技能目录名）")
    ap.add_argument("--against-git", default="", help="对比某个 git revision")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    cur = build_pack_map(args.root)
    target = args.pack
    if target not in cur:
        # 支持别名（`postmortem` -> `incident-postmortem`）
        from ctxport.pack import resolver
        try:
            target = resolver.AliasTable().from_packs(cur.values()).resolve(target)
        except resolver.AliasError as exc:
            print("%s。可用：%s" % (exc, ", ".join(sorted(cur))),
                  file=sys.stderr)
            return 1

    new = cur[target]
    if not args.against_git:
        print("用法：加 --against-git HEAD~1 来对比历史版本")
        print("当前 %s：%d 片段 · %d tokens"
              % (target, len(new.fragments), new.tokens))
        return 0

    src = str((new.meta or {}).get("source") or "")
    old = load_pack_from_git(args.root, args.against_git, src)
    if old is None:
        print("无法从 %s 读取 %s" % (args.against_git, src), file=sys.stderr)
        return 1

    d = diff_pack(old, new)
    if args.json:
        print(json.dumps(d, ensure_ascii=False, indent=2))
        return 0

    print("包 %s · %s → 当前" % (args.pack, args.against_git))
    print("tokens %d → %d（%+d）"
          % (d["tokens"]["before"], d["tokens"]["after"], d["tokens"]["delta"]))
    print()
    for kind, label in [("added", "新增"), ("changed", "修改"),
                        ("removed", "删除")]:
        items = d[kind]
        print("%s：%d 节" % (label, len(items)))
        for it in items:
            if kind == "changed":
                print("   %-20s %d → %d t" % (it["id"], it["before"],
                                              it["after"]))
            else:
                print("   %-20s %d t" % (it["id"], it["tokens"]))
    print("未变：%d 节" % len(d["unchanged"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
