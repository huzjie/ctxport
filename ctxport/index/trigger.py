"""触发匹配。

为什么不用「子串包含」就完事：
  子串匹配会把 `test` 命中 `latest`、`attest`、`contest`。
  用户说「帮我把这个测试跑一下」，于是连 `test-matrix`、`latest-release`
  都被唤醒——上下文里多了一堆无关步骤，模型注意力被稀释。

这里做三件事：
  1. 触发词按「词边界」匹配（CJK 没有空格，所以按字符边界退化为包含 +
     长度阈值，并且要求前后不是 ASCII 字母）
  2. 一条触发词命中算 1 分，权重可调；总分排序
  3. `fuzzy` 模式下容忍编辑距离 1（拼写错误 / 复数差异）
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Set, Tuple

CJK_MIN_LEN = 2


def _is_ascii_word_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "_-")


def contains_word(haystack: str, needle: str) -> bool:
    """按词边界判断，避免 test 命中 latest。"""
    if not needle:
        return False
    h = haystack.lower()
    n = needle.lower()

    if any(ord(c) > 127 for c in n):
        # 中文没有词边界，退化为包含；但要求长度 >= 2 减少误伤
        if len(n) < CJK_MIN_LEN:
            return False
        return n in h

    start = 0
    while True:
        idx = h.find(n, start)
        if idx < 0:
            return False
        before_ok = idx == 0 or not _is_ascii_word_char(h[idx - 1])
        end = idx + len(n)
        after_ok = end >= len(h) or not _is_ascii_word_char(h[end])
        if before_ok and after_ok:
            return True
        start = idx + 1


def edit_distance(a: str, b: str, cap: int = 2) -> int:
    """带上限的 Levenshtein，超过 cap 直接返回 cap+1（省时）。"""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > cap:
        return cap + 1
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        best = cur[0]
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            best = min(best, cur[j])
        if best > cap:
            return cap + 1
        prev = cur
    return prev[lb]


def score(text: str, triggers: Iterable[str], keywords: Iterable[str],
          mode: str = "keyword") -> Tuple[int, List[str]]:
    """返回 (分值, 命中列表)。"""
    hits: List[str] = []
    total = 0
    lower = text.lower()

    for t in triggers:
        ts = str(t).strip()
        if not ts:
            continue
        if mode == "exact":
            if ts.lower() == lower.strip():
                hits.append(ts)
                total += 3
        elif mode == "fuzzy":
            if contains_word(lower, ts) or edit_distance(lower, ts.lower()) <= 1:
                hits.append(ts)
                total += 3
        else:
            if contains_word(lower, ts):
                hits.append(ts)
                total += 3

    for k in keywords:
        ks = str(k).strip()
        if not ks:
            continue
        if mode == "exact":
            continue
        if contains_word(lower, ks):
            if ks not in hits:
                hits.append(ks)
                total += 2

    return total, sorted(set(hits))


def match_all(text: str, candidates: List[Tuple[str, List[str], List[str]]],
              mode: str = "keyword") -> List[Tuple[str, int, List[str]]]:
    """对一批候选打分并排序（分值降序、id 升序保证稳定）。"""
    out: List[Tuple[str, int, List[str]]] = []
    for ident, triggers, keywords in candidates:
        s, hits = score(text, triggers, keywords, mode)
        if s > 0:
            out.append((ident, s, hits))
    out.sort(key=lambda x: (-x[1], x[0]))
    return out


def expand_query(text: str) -> List[str]:
    """把任务描述拆成「可能是触发词」的候选。

    不做分词（没有词典），只做：
      - 英文/数字连字符词 2~32 字符
      - 连续 CJK 串切成 2~4 字滑窗
    """
    out: List[str] = []
    buf = []
    for ch in text:
        if ch.isascii() and (ch.isalnum() or ch in "_-."):
            buf.append(ch)
        else:
            if buf:
                word = "".join(buf)
                if 2 <= len(word) <= 32:
                    out.append(word)
                buf = []
    if buf:
        w = "".join(buf)
        if 2 <= len(w) <= 32:
            out.append(w)

    cjk_run: List[str] = []
    for ch in text:
        if not ch.isascii() and ch.isalpha():
            cjk_run.append(ch)
        else:
            out.extend(_cjk_windows(cjk_run))
            cjk_run = []
    out.extend(_cjk_windows(cjk_run))

    seen: Set[str] = set()
    uniq: List[str] = []
    for w in out:
        if w not in seen:
            seen.add(w)
            uniq.append(w)
    return uniq


def _cjk_windows(run: List[str]) -> List[str]:
    s = "".join(run)
    if len(s) < CJK_MIN_LEN:
        return []
    if len(s) <= 4:
        return [s]
    out = []
    for width in (2, 3, 4):
        for i in range(0, len(s) - width + 1):
            out.append(s[i:i + width])
    return out


def coverage(text: str, triggers: Iterable[str]) -> float:
    """触发词覆盖率，用于 lint：「这个词写了但从来没命中过」。"""
    ts = [str(t) for t in triggers if str(t).strip()]
    if not ts:
        return 0.0
    hit = sum(1 for t in ts if contains_word(text, t))
    return round(hit / len(ts), 3)
