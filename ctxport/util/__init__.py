"""工具层：确定性基础件。

这一层不许 import `time` / `random` / `os.environ`（除 entrypoint）。
理由很实在：上下文装载计划一旦不确定，「同样是今天、同样配置、产出不同」
这件事就永远查不清。
"""

from __future__ import annotations
