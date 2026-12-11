"""版本常量。单独成模块，避免 cli/commands.py 与 version.py 循环导入。"""

from __future__ import annotations

from ctxport.version import BUILD_ID, __version__

VERSION_LINE = "ctxport %s (%s)" % (__version__, BUILD_ID)
BUILD_VERSION_LINE = VERSION_LINE

FEATURE_FLAGS = {
    "template": True,
    "gateway": True,
    "telemetry": True,
    "multi_profile": True,
}
