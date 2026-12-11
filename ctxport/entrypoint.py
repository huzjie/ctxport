#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ctxport 命令行入口（安装后可用 `ctxport` 调用）。"""

from __future__ import annotations

import sys

from ctxport.cli.main import main

if __name__ == "__main__":
    sys.exit(main())
