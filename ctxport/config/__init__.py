"""配置层。

三层覆盖，后者覆盖前者：
    configs/defaults.yaml    内置默认
    ctxport.yaml             仓库根配置
    profiles/<name>.yaml     profile 覆盖（`--profile`）

合并语义是「深合并 + 列表整段替换」：
列表做元素拼接会让「删掉一条 skill」变成不可表达的操作。
"""

from __future__ import annotations
