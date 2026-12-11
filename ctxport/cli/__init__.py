"""CLI 层。

命令设计原则：每条命令有一个「给人看」和一个「给机器看」的输出。
机器可读的一律走 `--json`，不靠 grep 我的人读文案——文案一改上游就断。
"""

from __future__ import annotations
