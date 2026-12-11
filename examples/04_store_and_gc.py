#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""示例 4：CAS 落盘 + 完整性校验 + 回收。

运行：python examples/04_store_and_gc.py
会写临时目录，跑完自动清理。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ctxport.pack import gc as gc_mod  # noqa: E402
from ctxport.pack import integrity as ig  # noqa: E402
from ctxport.pack import splitter  # noqa: E402
from ctxport.pack import store as store_mod  # noqa: E402

SKILL = """# 缓存

## 策略

L1 进程内，L2 Redis。

## 失效

改配置后必须主动清 L2，否则会读到旧值。
"""


def main() -> int:
    root = tempfile.mkdtemp(prefix="ctxport-demo-")
    try:
        s = store_mod.PackStore(root)
        pack = splitter.split_skill("cache", SKILL)

        a1 = s.put(pack.to_dict())
        print("写入 v1 → %s" % ig.short(a1, 16))

        # 改内容 → 新地址（内容寻址的核心特性）
        pack2 = splitter.split_skill("cache", SKILL + "\n## 补充\n\n新增一节。\n")
        a2 = s.put(pack2.to_dict())
        print("写入 v2 → %s" % ig.short(a2, 16))
        print("两个版本共存：v1 仍可读出 → %r"
              % (s.get(a1)["fragments"][0]["body"].splitlines()[0]))

        print()
        print("存储统计：%s" % s.stat())
        print("全量校验：%s" % s.verify_all())

        print()
        print("== 模拟 bit-rot ==")
        path = s.path_for(a1)
        blob = bytearray(open(path, "rb").read())
        blob[-6] ^= 0xFF
        with open(path, "wb") as f:
            f.write(bytes(blob))
        try:
            s.get(a1)
        except ig.Corruption as exc:
            print("损坏被抓住：%s" % exc)
        print("校验结果：%s" % s.verify_all()["corrupt"])

        print()
        print("== 回收（dry-run，只有 a2 可达）==")
        plan = gc_mod.plan(s, reachable_addrs=[a2], grace_days=0)
        print("计划删除 %d 个，可释放 %.1f KB"
              % (len(plan.drop), plan.bytes_reclaimable / 1024.0))
        out = gc_mod.collect(s, plan, apply=False)
        print("未加 --apply，实际删除 %d 个" % out["deleted"])
        return 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
