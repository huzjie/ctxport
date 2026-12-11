"""ctxport 命令行入口（python -m ctxport）。"""

from __future__ import annotations

import sys

from ctxport.cli.main import main

if __name__ == "__main__":
    sys.exit(main())
