"""哈希与小指纹。

用途有三个，都对「稳定性」敏感：
  1. 内容指纹 -> 计划里判断「文件改没改」
  2. 模板名归一 —— 名字不参与内容指纹（见 template.py 解释）
  3. 缓存键 —— 必须跨进程一致，所以不用 `hash()`
"""

from __future__ import annotations

import hashlib
from typing import Iterable, List


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def short(text: str, n: int = 12) -> str:
    """短指纹。计划文件里人眼可读、对比方便。"""
    return sha256_text(text)[:n]


def fold(*parts: object) -> str:
    """把若干值折成一个稳定 key。

    每段前面加长度前缀，避免 ("ab","c") 与 ("a","bc") 撞到同一串。
    """
    acc = hashlib.sha256()
    for p in parts:
        s = p if isinstance(p, str) else repr(p)
        b = s.encode("utf-8")
        acc.update(b"%d:" % len(b))
        acc.update(b)
    return acc.hexdigest()


def fold_short(*parts: object) -> str:
    return fold(*parts)[:16]


def hamming_hex(a: str, b: str) -> int:
    """两个十六进制串的位差。用于「指纹漂移了多少」的可观测指标。"""
    if len(a) != len(b):
        return -1
    diff = 0
    for ca, cb in zip(a, b):
        try:
            x = int(ca, 16) ^ int(cb, 16)
        except ValueError:
            return -1
        while x:
            diff += x & 1
            x >>= 1
    return diff


def merkle(items: Iterable[str]) -> str:
    """对一串已经排好序的指纹再做一次折叠，得到集合级指纹。"""
    ordered: List[str] = sorted(items)
    return fold(*ordered)
