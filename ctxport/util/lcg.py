"""确定性随机数。

为什么不用 `random`：
  CPython 3.8 / 3.9 / 3.11 / 3.13 之间 `Random.choice`、`sample`、`shuffle`
  的实现都改过（sample 从 `_randbelow` 换成 pool 采样），
  `random.Random(seed).choice(xs)` 在跨版本回放时会给出不同结果。
  上下文装载要做 A/B 分流与可复现采样，必须跨版本逐字节一致。

所以这里是一个自带的 32 位 LCG（Numerical Recipes 参数）：
    state = (1664525 * state + 1013904223) & 0xFFFFFFFF
它的质量不够做密码学，但对「稳定分桶」完全够用，且实现只有一个表达式，
不可能随 Python 版本变化。
"""

from __future__ import annotations

from typing import List, Sequence, TypeVar

T = TypeVar("T")

_MUL = 1664525
_INC = 1013904223
_MASK = 0xFFFFFFFF


class Lcg:
    """32 位线性同余发生器。

    注意 `next_u32` 的返回值是「新状态」，即第一次调用返回的是
    `seed` 推进一次后的值——这一点在测试里被 50 个固定输出钉住，
    改动会立刻被发现。
    """

    __slots__ = ("_state",)

    def __init__(self, seed: int = 0) -> None:
        self._state = int(seed) & _MASK

    @property
    def state(self) -> int:
        return self._state

    def next_u32(self) -> int:
        self._state = (_MUL * self._state + _INC) & _MASK
        return self._state

    def next_float(self) -> float:
        """[0, 1) 区间。分母用 2**32 而不是 2**32-1，保证严格小于 1。"""
        return self.next_u32() / 4294967296.0

    def below(self, n: int) -> int:
        """[0, n) 的整数，无模偏置。

        直接 `next_u32() % n` 在 n 不整除 2**32 时有偏置；
        用取高位乘法的做法（`>> 32`）偏差可以忽略不计，且实现简单。
        """
        if n <= 0:
            raise ValueError("below() 需要正整数，收到 %r" % (n,))
        return (self.next_u32() * n) >> 32

    def choice(self, seq: Sequence[T]) -> T:
        if not seq:
            raise IndexError("choice() 作用在空序列上")
        return seq[self.below(len(seq))]

    def shuffle(self, items: List[T]) -> None:
        """原地 Fisher-Yates。正向遍历，与实现无关。"""
        for i in range(len(items) - 1, 0, -1):
            j = self.below(i + 1)
            items[i], items[j] = items[j], items[i]


def seed_from_text(text: str, salt: str = "") -> int:
    """把任意字符串折成 32 位种子（FNV-1a 32 位）。

    不用 `hash()`：Python 3.3+ 的 str hash 默认带随机化，
    同一个字符串跨进程结果不同，直接毁掉可复现性。
    """
    h = 0x811C9DC5
    data = (salt + "\x00" + text).encode("utf-8")
    for byte in data:
        h ^= byte
        h = (h * 0x01000193) & _MASK
    return h


def bucket_of(key: str, buckets: int = 100) -> int:
    """稳定分桶：同一个 key 永远落在同一个桶里（跨进程、跨版本）。"""
    if buckets <= 0:
        raise ValueError("buckets 必须为正")
    return seed_from_text(key) % buckets
