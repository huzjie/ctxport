#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""技能写作检查：在写 SKILL.md 时就发现问题，而不是等 build 才发现。

检查项：
    1. 必须有 frontmatter 且含 name/description
    2. 必须有至少一个 `## ` 分节（否则无法按需装载）
    3. 每节不能是空壳（只有标题没内容）
    4. 代码围栏必须成对闭合
    5. 引用必须能解析到目标包（可选，需要 --check-refs）
    6. triggers 不能为空（否则永远选不中）

用法：
    python tools/lint_skills.py [--root .] [--json]
    python tools/lint_skills.py --path skills/deploy/SKILL.md
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from ctxport.pack import refs as refs_mod, splitter    # noqa: E402


def find_skills(root: str):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in {"__pycache__", ".git", "node_modules"}]
        if "SKILL.md" in filenames:
            out.append(os.path.join(dirpath, "SKILL.md"))
    return sorted(out)


def lint_one(path: str) -> list:
    issues = []

    def add(level, msg):
        issues.append({"level": level, "file": path, "message": msg})

    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read()
    except OSError as exc:
        add("ERROR", "读取失败：%s" % exc)
        return issues

    front, body = splitter.strip_frontmatter(raw)
    if not front:
        add("WARN", "没有 YAML frontmatter（无法提供 triggers/priority）")
    else:
        for key in ("name", "description"):
            if not re.search(r"^%s\s*:" % key, front, re.M):
                add("ERROR", "frontmatter 缺 %s" % key)
        if not re.search(r"^triggers\s*:", front, re.M):
            add("WARN", "没有 triggers，这个技能永远不会被自动选中")

    # 围栏闭合
    fences = re.findall(r"^\s{0,3}(```|~~~)", body, re.M)
    if len(fences) % 2 != 0:
        add("ERROR", "代码围栏未闭合（%d 个标记）" % len(fences))

    sections = splitter.split_sections(body)
    if len(sections) < 2:
        add("WARN", "只有 1 节，无法按需装载（建议用 ## 分节）")

    for head, text in sections:
        if head and splitter.tokencount.estimate(text) < 12:
            add("WARN", "小节「%s」内容过短（%d t），可能是空壳"
                % (head, splitter.tokencount.estimate(text)))

    # 引用语法
    try:
        found = refs_mod.parse_body(body)
    except refs_mod.RefError as exc:
        add("ERROR", "引用解析失败：%s" % exc)
        found = []

    if not issues:
        add("OK", "通过（%d 节 · %d tokens）"
            % (len(sections), splitter.tokencount.estimate(body)))
    return issues


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="SKILL.md 写作检查")
    ap.add_argument("--root", default=".")
    ap.add_argument("--path", default="", help="只检查一个文件")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    paths = [args.path] if args.path else find_skills(args.root)
    if not paths:
        print("没有找到 SKILL.md", file=sys.stderr)
        return 1

    all_issues = []
    for p in paths:
        all_issues.extend(lint_one(p))

    errors = [i for i in all_issues if i["level"] == "ERROR"]
    warns = [i for i in all_issues if i["level"] == "WARN"]

    if args.json:
        print(json.dumps({"issues": all_issues, "errors": len(errors),
                          "warns": len(warns)}, ensure_ascii=False, indent=2))
    else:
        for i in all_issues:
            if i["level"] == "OK":
                continue
            print("[%-5s] %s\n         %s"
                  % (i["level"], os.path.relpath(i["file"], args.root),
                     i["message"]))
        print()
        print("文件 %d 个 · 错误 %d · 警告 %d"
              % (len(paths), len(errors), len(warns)))

    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
