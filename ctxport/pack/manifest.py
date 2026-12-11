# -*- coding: utf-8 -*-
"""包清单的读写与校验（工作区层）。

与 `model.WorkspaceManifest` 的分工：
    model 里的清单是**运行时数据结构**（内存里的字典）
    这里的是**文件格式**（带偏移、带 schema 校验、带原子写）

为什么要分成两处：装载路径要快，不能每次都做 schema 校验和 IO；
而写入路径要稳，必须校验 + 原子替换。混在一起会两头都不满意。
"""

from __future__ import annotations

import json
import os
import time
from typing import Dict, Iterable, List, Optional, Tuple

from .model import Pack, PackError, WorkspaceManifest

MANIFEST_NAME = "packs.json"
MANIFEST_SCHEMA = "ctxport.packs-file/1"


class ManifestFile:
    """packs.json 的读写封装。"""

    def __init__(self, root: str) -> None:
        self.root = os.path.abspath(root)
        self.path = os.path.join(self.root, MANIFEST_NAME)

    # -- 读写 -------------------------------------------------------------

    def exists(self) -> bool:
        return os.path.isfile(self.path)

    def load(self) -> WorkspaceManifest:
        if not self.exists():
            return WorkspaceManifest()
        with open(self.path, encoding="utf-8") as f:
            data = json.load(f)
        schema = data.get("schema")
        if schema != MANIFEST_SCHEMA:
            # 兼容旧的无 schema 版本，但只读不写回
            if "entries" not in data:
                raise PackError("清单格式不可识别：%s" % self.path)
        return WorkspaceManifest.from_dict(
            {"schema": WorkspaceManifest.SCHEMA,
             "entries": data.get("entries") or {}})

    def save(self, m: WorkspaceManifest, *, build_id: str = "") -> str:
        """原子写入。返回写入路径。"""
        payload = {
            "schema": MANIFEST_SCHEMA,
            "generated_at": int(time.time()),
            "build_id": build_id,
            "entries": {k: dict(v) for k, v in sorted(m.entries.items())},
            "stats": manifest_stats(m),
        }
        os.makedirs(self.root, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2,
                      sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        return self.path


def manifest_stats(m: WorkspaceManifest) -> Dict[str, int]:
    toks = sum(int(e.get("tokens", 0)) for _k, e in m.entries.items())
    frags = sum(int(e.get("fragments", 0)) for _k, e in m.entries.items())
    return {"packs": len(m.entries), "tokens": toks, "fragments": frags}


def rebuild(packs: Iterable[Pack]) -> WorkspaceManifest:
    m = WorkspaceManifest()
    for p in packs:
        m.put(p)
    return m


def diff(old: WorkspaceManifest,
         new: WorkspaceManifest) -> Dict[str, List[str]]:
    old_ids = {k: v.get("fingerprint", "") for k, v in old.entries.items()}
    new_ids = {k: v.get("fingerprint", "") for k, v in new.entries.items()}
    added = sorted(set(new_ids) - set(old_ids))
    removed = sorted(set(old_ids) - set(new_ids))
    changed = sorted(k for k in set(old_ids) & set(new_ids)
                     if old_ids[k] != new_ids[k])
    return {"added": added, "removed": removed, "changed": changed}


def validate_entries(entries: Dict[str, Dict]) -> List[str]:
    """校验清单条目的必要字段。"""
    problems: List[str] = []
    for pid, e in sorted(entries.items()):
        if not isinstance(e, dict):
            problems.append("%s：条目不是对象" % pid)
            continue
        if not e.get("fingerprint"):
            problems.append("%s：缺 fingerprint" % pid)
        if not isinstance(e.get("tokens", 0), int):
            problems.append("%s：tokens 不是整数" % pid)
        # shard 是内容地址的两级前缀（`ab/cd`），由 build 写入。
        # 校验它必须是「两段十六进制」而不是任意含斜杠的串 ——
        # 太松会让拼错的路径混过去，回收时被判成不可达对象。
        shard = e.get("shard")
        if shard:
            segs = str(shard).split("/")
            if len(segs) != 2 or not all(
                    s and all(c in "0123456789abcdef" for c in s)
                    for s in segs):
                problems.append("%s：shard 应为两段十六进制（如 ab/cd），"
                                "实际 %r" % (pid, shard))
    return problems


def summarize(entries: Dict[str, Dict], top: int = 10) -> Dict[str, object]:
    """给 `pack list` 用的人类可读摘要。"""
    rows: List[Tuple[int, str, int, str]] = []
    for pid, e in entries.items():
        rows.append((int(e.get("tokens", 0)), pid,
                     int(e.get("fragments", 0)), str(e.get("skill", ""))))
    rows.sort(reverse=True)
    total = sum(r[0] for r in rows)
    return {
        "packs": len(rows),
        "tokens": total,
        "largest": [{"pack": r[1], "tokens": r[0], "fragments": r[2]}
                    for r in rows[:top]],
        "smallest": [{"pack": r[1], "tokens": r[0]} for r in rows[-top:][::-1]],
    }


def merge_into(base: WorkspaceManifest,
               packs: Iterable[Pack]) -> WorkspaceManifest:
    """把一批包合并进现有清单（不删除不在本批中的条目）。"""
    for p in packs:
        base.put(p)
    return base
