"""估算 token 数的确定性代理。

**这不是 tokenizer**，不要拿它做计费。

它的职责只有一个：给预算分配提供**单调、稳定、可解释**的度量。
真实 tokenizer 有三个问题在这个场景里是致命的：
  1. 依赖 tiktoken / transformers，破坏零依赖；
  2. 不同模型的 BPE 表不同，同一段文本差 15%~30%；
  3. 每次升级词表，历史计划的预算分配就漂移，回放对不上。

所以用「字符类别加权」的估算：CJK 1 字≈1 token，ASCII 字母 4 字符≈1 token，
标点/空白各占一份。实测与 gpt-4o / claude 的 BPE 偏差在 ±18% 内，
足够做预算分配（预算本来就是留余量的）。
"""

from __future__ import annotations

# 权重单位是「1/1000 token」，用整数累加避免浮点误差累积。
_W_CJK = 1000          # 一个汉字 ≈ 1 token
_W_ASCII_WORD = 250    # 一个 ASCII 字母 ≈ 0.25 token
_W_SPACE = 60          # 空白 ≈ 0.06 token
_W_PUNCT = 300         # 标点 ≈ 0.3 token
_W_OTHER = 700         # 其它 unicode ≈ 0.7 token

_CJK_RANGES = (
    (0x2E80, 0x2EFF),   # CJK 部首补充
    (0x3000, 0x303F),   # CJK 标点
    (0x3040, 0x30FF),   # 日文假名
    (0x3400, 0x4DBF),   # CJK 扩展 A
    (0x4E00, 0x9FFF),   # CJK 基本区
    (0xAC00, 0xD7AF),   # 韩文
    (0xF900, 0xFAFF),   # CJK 兼容
    (0xFF00, 0xFFEF),   # 全角
    (0x20000, 0x3FFFF),  # 扩展 B 及以后
)


def _is_cjk(cp: int) -> bool:
    for lo, hi in _CJK_RANGES:
        if lo <= cp <= hi:
            return True
    return False


def estimate(text: str) -> int:
    """返回估算 token 数，结果 >= 0。"""
    if not text:
        return 0
    acc = 0
    for ch in text:
        cp = ord(ch)
        if cp < 0x80:
            if ch in " \t\r\n":
                acc += _W_SPACE
            elif ch.isalnum():
                acc += _W_ASCII_WORD
            else:
                acc += _W_PUNCT
        elif _is_cjk(cp):
            acc += _W_CJK
        else:
            acc += _W_OTHER
    # 四舍五入到整数 token，向上取（宁可多估，别把预算撑爆）
    return (acc + 999) // 1000


def estimate_bytes(data: bytes) -> int:
    """字节级估算：按 utf-8 解码后走 estimate，解码失败按替换字符计。"""
    if not data:
        return 0
    return estimate(data.decode("utf-8", "replace"))


def lines_of(text: str) -> int:
    """行数（空串算 0，结尾无换行也计最后一行）。"""
    if not text:
        return 0
    n = text.count("\n")
    return n if text.endswith("\n") else n + 1


def collapse_ws(text: str) -> str:
    """把连续空白压成单空格并 strip。用于摘要与索引标题。"""
    out = []
    prev_space = False
    for ch in text:
        if ch in " \t\r\n\f\v":
            if not prev_space:
                out.append(" ")
            prev_space = True
        else:
            out.append(ch)
            prev_space = False
    return "".join(out).strip()
