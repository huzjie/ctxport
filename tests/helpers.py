"""测试辅助：临时工作区构造器。

搭一个「像真的」的小仓库比 mock 一堆对象有用得多——
真实的 bug 往往出在「两份文件同时存在时谁覆盖谁」这种地方。
"""

from __future__ import annotations

import os
import shutil
import tempfile
from typing import Dict, Optional

SKILL_TMPL = """---
name: {id}
description: {desc}
triggers: [{triggers}]
priority: {priority}
{deps}{extra}---

# {id}

## 步骤

1. 第一步
2. 第二步

## 示例

```
echo hi
```
"""

AGENTS_TMPL = """---
name: {name}
{scope}always_apply: {always}
{rules}---

# {name}

正文内容。
"""


class TempWorkspace:
    def __init__(self) -> None:
        self.root = tempfile.mkdtemp(prefix="ctxport-test-")

    def write(self, rel: str, content: str) -> str:
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        return path

    def skill(self, sid: str, desc: str = "示例技能", triggers: str = "deploy",
              priority: int = 50, deps: Optional[str] = None,
              extra: str = "") -> str:
        dep_line = "dependencies: [%s]\n" % deps if deps else ""
        return self.write("skills/%s/SKILL.md" % sid,
                          SKILL_TMPL.format(id=sid, desc=desc, triggers=triggers,
                                            priority=priority, deps=dep_line,
                                            extra=extra))

    def agents(self, rel: str = "AGENTS.md", name: str = "root",
               scope: Optional[str] = None, always: bool = True,
               rules: str = "style: spaces\n") -> str:
        scope_line = "scope: [%s]\n" % scope if scope else ""
        return self.write(rel, AGENTS_TMPL.format(
            name=name, scope=scope_line, always="true" if always else "false",
            rules=rules))

    def tools(self, rel: str = "specs/mcp.json",
              tools: Optional[Dict[str, Dict]] = None) -> str:
        import json
        payload = {"server": "test", "tools": list((tools or {}).values())}
        if not tools:
            payload["tools"] = [{
                "name": "read_file",
                "description": "读取文件。",
                "inputSchema": {"type": "object",
                                "properties": {"path": {"type": "string"}},
                                "required": ["path"]},
            }]
        return self.write(rel, json.dumps(payload, ensure_ascii=False))

    def config(self, text: str) -> str:
        return self.write("ctxport.yaml", text)

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def __enter__(self) -> "TempWorkspace":
        return self

    def __exit__(self, *exc: object) -> None:
        self.cleanup()


def minimal_config(**budget) -> str:
    total = budget.pop("total", 20000)
    strategy = budget.pop("strategy", "shrink-flex")
    return ("version: 1\n"
            "workspace:\n  cwd: '.'\n"
            "budget:\n  total: %d\n  strategy: %s\n"
            "  reserve:\n    system: 100\n    tools: 100\n    output: 100\n"
            "skills:\n  mode: index\n  max_index_entries: 40\n"
            "tools:\n  detail: brief\n  max_tools: 20\n"
            % (total, strategy))
