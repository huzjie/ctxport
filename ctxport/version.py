"""版本与构建标识。

计划文件里会带 BUILD_ID，用于判断「同一份仓库、同一次编译」。
不引入 time.time()：构建号由环境或常量决定，保证可复现。
"""

__version__ = "1.0.0"

# 与 __version__ 分开：版本号表示 API 契约，构建号表示内容指纹基线。
BUILD_ID = "ctxport-1.0.0-r1"

SCHEMA_VERSION = 1
"""Context Plan 的 JSON schema 版本。改结构必须递增。"""
