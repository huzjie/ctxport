# -*- coding: utf-8 -*-
"""包装载器：选择性装载 + 预算感知 + 引用展开。

一次装载回答三个问题：
  1. 该装哪些片段？（must 全装 → 其余按 order 装到预算为止）
  2. 装不下时丢什么、怎么记？（绝不静默丢）
  3. 引用怎么展开？（`@pack:x#y` → 实际内容，或明确标记未解析）

**装载顺序是硬约束**：must 片段永远先装，即使它让预算超支。
理由：must 里放的是安全约束和前置条件，丢它比超预算危险得多 ——
超预算最多是报错，丢约束是模型在没有约束的情况下直接行动。
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import integrity as ig
from . import metrics
from . import refs as refs_mod
from ..util import tokencount
from .model import (KIND_MUST, Fragment, Pack, PackError, token_budget_split)
from .store import PackStore, StoreError

RENDER_MODE_FULL = "full"
RENDER_MODE_HEAD = "head"
RENDER_MODE_INDEX = "index"
RENDER_MODE_SKIP = "skip"


class LoadedFragment:
    __slots__ = ("fid", "kind", "heading", "text", "tokens", "mode")

    def __init__(self, fid: str, kind: str, heading: str, text: str,
                 tokens: int, mode: str) -> None:
        self.fid = fid
        self.kind = kind
        self.heading = heading
        self.text = text
        self.tokens = tokens
        self.mode = mode

    def to_dict(self) -> Dict[str, object]:
        return {"id": self.fid, "kind": self.kind, "heading": self.heading,
                "tokens": self.tokens, "mode": self.mode}


class LoadResult:
    """一次装载的完整结果，含可审计的决策记录。"""

    __slots__ = ("pack_id", "fragments", "dropped", "unresolved", "tokens",
                 "budget", "degraded", "notes")

    def __init__(self, pack_id: str) -> None:
        self.pack_id = pack_id
        self.fragments: List[LoadedFragment] = []
        self.dropped: List[str] = []
        self.unresolved: List[str] = []
        self.tokens = 0
        self.budget = 0
        self.degraded = False
        self.notes: List[str] = []

    @property
    def text(self) -> str:
        return "\n\n".join(f.text for f in self.fragments if f.text.strip())

    def to_dict(self) -> Dict[str, object]:
        return {
            "pack": self.pack_id,
            "tokens": self.tokens,
            "budget": self.budget,
            "degraded": self.degraded,
            "fragments": [f.to_dict() for f in self.fragments],
            "dropped": list(self.dropped),
            "unresolved": list(self.unresolved),
            "notes": list(self.notes),
            "chars": len(self.text),
        }


# ---------------------------------------------------------------------------
# 引用展开
# ---------------------------------------------------------------------------

def _render_ref(target: LoadResult, ref: refs_mod.Ref, mode: str) -> str:
    """把一条引用渲染成可读文本。"""
    body = target.text if target else ""
    if mode == RENDER_MODE_SKIP:
        return ""
    if not target:
        # 未解析必须留痕，否则读者以为「这里原本就没有内容」
        return "> ⚠️ 未解析引用：`%s`（目标包缺失，已跳过）" % ref.raw
    if mode == RENDER_MODE_INDEX:
        heads = [f.heading for f in target.fragments]
        return "\n".join("- %s" % h for h in heads)
    if mode == RENDER_MODE_HEAD:
        return body[:400].rstrip() + ("…" if len(body) > 400 else "")
    return body


def expand(result: LoadResult, packs: Dict[str, Pack], *,
           depth: int = 2, mode: str = RENDER_MODE_FULL,
           max_chars: int = 20000,
           per_pack_budget: Optional[int] = None) -> LoadResult:
    """展开正文里的引用。递归深度受限，且成环立即降级。

    `per_pack_budget`：被引用包各自的装载预算。不传就按整包装，
    这时「引用展开」很容易把上下文撑爆 —— 所以默认值是 None 而非无上限，
    由调用方显式给出，不给就退化为「被引用包全文装载」并记降级。
    """
    if depth <= 0:
        return result

    known_frags = {pid: {f.fid for f in p.fragments}
                   for pid, p in packs.items()}

    for frag in result.fragments:
        try:
            found = refs_mod.parse_body(frag.text)
        except refs_mod.RefError as exc:
            result.notes.append("fragment %s 引用解析失败：%s"
                                % (frag.fid, exc))
            result.degraded = True
            continue
        if not found:
            continue

        mapping: Dict[str, str] = {}
        added = 0
        for r in found:
            # 自引用/环检测：指向自己就算成环
            if r.pack == result.pack_id:
                result.notes.append("检测到自引用 %s（已截断）" % r.raw)
                result.degraded = True
                mapping[r.raw] = "> ⚠️ 自引用已截断（防止无限展开）：`%s`" % r.raw
                continue

            target = packs.get(r.pack)
            if target is None:
                result.unresolved.append(r.raw)
                mapping[r.raw] = ("> ⚠️ 未解析引用：`%s`（目标包缺失，已跳过）"
                                  % r.raw)
                continue

            if r.fragment and r.fragment not in known_frags.get(r.pack, set()):
                result.unresolved.append(r.raw)
                mapping[r.raw] = ("> ⚠️ 未解析引用：`%s`（目标片段不存在）"
                                  % r.raw)
                continue

            sub = select(
                LoadResult(r.pack), per_pack_budget,
                fragments=[r.fragment] if r.fragment else None, pack=target)
            text = _render_ref(sub, r, mode)
            if added + len(text) > max_chars:
                result.notes.append(
                    "引用展开超出 %d 字符预算，剩余标记为未展开" % max_chars)
                result.degraded = True
                mapping[r.raw] = "> ⚠️ 引用 `%s` 因预算未展开" % r.raw
                continue
            mapping[r.raw] = text
            added += len(text)

        frag.text = refs_mod.rewrite(frag.text, mapping)

    if depth > 1:
        result = expand(result, packs, depth=depth - 1, mode=mode,
                        max_chars=max_chars, per_pack_budget=per_pack_budget)
    return result


# ---------------------------------------------------------------------------
# 片段选择
# ---------------------------------------------------------------------------

def _heads(text: str, max_lines: int = 8, max_chars: int = 160,
           target_tokens: Optional[int] = None) -> str:
    """把片段压成「标题 + 首句」，用于预算紧时的降级。

    四条规则，每条都对应一次真实的取舍：

    1. **短正文默认不降级**。一段 20 字的正文压成标题还是 20 字，
       加省略号反而更占 token 且丢信息。
    2. **但给了 target_tokens 就必须压到那个额度以下**。这是关键：
       "太短就不压" 和 "必须压到 N token" 是两件事，混在一起会出现
       「文本很短 → 不降级 → 仍然装不下 → 整段丢弃」，降级逻辑等于不存在。
    3. **标题优先**。有 `##` 结构时留标题能保住「这节讲什么」。
    4. **首句兜底**。没有标题结构时取第一句（到句号为止）。
       截到半句话比不给更糟 —— 模型会把断句当成完整语义。
    """
    src = (text or "").strip()
    if not src:
        return ""

    budget_hit = (target_tokens is not None
                  and tokencount.estimate(src) > target_tokens)
    # 规则 1：够短且没被要求压缩，原样返回
    if not budget_hit and (len(src) <= 60
                           or tokencount.estimate(src) <= 12):
        return src

    lines = [ln.rstrip() for ln in src.splitlines() if ln.strip()]
    heads = [ln for ln in lines
             if ln.lstrip().startswith("#")
             or ln.rstrip().endswith(("：", ":"))]

    if heads and not budget_hit:
        out = heads[:max_lines]
        if len(heads) > max_lines:
            out.append("…（更多小节已省略）")
        return "\n".join(out)

    first = lines[0] if lines else ""
    for sep in ("。", "！", "？", ". ", "；"):
        idx = first.find(sep)
        if 0 <= idx < max_chars:
            first = first[:idx + len(sep)]
            break

    if target_tokens is None:
        return first[:max_chars] + ("…" if len(first) > max_chars else "")

    # 规则 2：按目标额度硬压。留出 1 token 余量给结尾的 `…`，
    # 否则压完总是比目标多 1，外层判断不通过，等于没压。
    target = max(2, int(target_tokens))
    limit_chars = max(6, target * 2)
    cut = first[:limit_chars]
    while cut and tokencount.estimate(cut + "…") > target:
        limit_chars -= 2
        if limit_chars < 4:
            break
        cut = first[:limit_chars]
    return (cut.rstrip("，、；,") + "…") if cut else "…"


def select(result: LoadResult, budget: Optional[int] = None,
           *, fragments: Optional[Sequence[str]] = None,
           pack: Optional[Pack] = None,
           allow_head_degrade: bool = True) -> LoadResult:
    """在一个包内挑选片段（不涉及跨包引用）。

    装填顺序（这个顺序是方案的核心，改它会直接毁掉收益）：
      1. must 片段优先装（守安全约束，超预算也装）
      2. 其余片段按 order 顺序，能全文就全文
      3. 全文装不下就降级为「标题 + 省略」，而不是整段丢掉
      4. 连降级预算都没有才丢，并记录到 dropped

    第 3 步是关键。第一版的做法是「按预算切两堆，切到就停」，
    结果一个 200 token 预算直接把所有非必须片段丢掉，装出来只剩前言 ——
    这不是降级，这是功能失效。降级应该是「少给细节」，
    不是「这部分内容你看不到」。
    """
    if pack is None:
        raise PackError("select 需要 pack 参数")
    result.budget = int(budget if budget is not None else pack.tokens)

    wanted: List[Fragment]
    if fragments:
        by_id = pack.by_id()
        wanted = []
        for fid in fragments:
            f = by_id.get(fid)
            if f is None:
                # 指定了不存在的片段必须报出来，而不是静默当成「全部」
                result.unresolved.append("#" + fid)
                result.degraded = True
                continue
            wanted.append(f)
        # 指定的片段各自的 requires 也要带上
        seen = {f.fid for f in wanted}
        queue = list(wanted)
        while queue:
            cur = queue.pop()
            for req in cur.requires:
                if req in seen:
                    continue
                rf = by_id.get(req)
                if rf is not None:
                    seen.add(req)
                    wanted.append(rf)
                    queue.append(rf)
        wanted.sort(key=lambda f: (f.order, f.fid))
    else:
        wanted = list(pack.ordered)

    used = 0
    # must 优先：先装必须片段，再装其余，避免可选片段把预算吃光
    ordered = ([f for f in wanted if f.kind == KIND_MUST] +
               [f for f in wanted if f.kind != KIND_MUST])

    # 剩余预算为负时（must 已经超支），可选片段仍然给一个「最小摘要」额度。
    # 理由：一条 8 token 的「本节要点」和一个完全消失的章节相比，
    # 前者能让模型知道「这里还有东西」，后者会让它以为技能就到这儿了。
    # 这是懒装载最容易被忽略的一档：预算已经爆了不等于信息应该归零。
    MIN_TAIL = 6

    for f in ordered:
        remaining = result.budget - used

        if f.kind == KIND_MUST:
            # must 无条件全文装，不参与预算判断
            result.fragments.append(LoadedFragment(
                fid=f.fid, kind=f.kind, heading=f.heading, text=f.body,
                tokens=f.tokens, mode=RENDER_MODE_FULL))
            used += f.tokens
            if remaining < 0:
                result.notes.append(
                    "必须片段 %s 让预算超支 %d tokens（按设计保留）"
                    % (f.fid, -remaining))
                result.degraded = True
            continue

        if f.tokens <= remaining:
            result.fragments.append(LoadedFragment(
                fid=f.fid, kind=f.kind, heading=f.heading, text=f.body,
                tokens=f.tokens, mode=RENDER_MODE_FULL))
            used += f.tokens
            continue

        # 降级额度 = 剩余预算与保底额度中的较大者。
        # remaining 可能是负数（must 已超支），保底额度保证「信息不归零」：
        # 一条 8 token 的要点摘要比整节消失好得多。
        allow = max(remaining, MIN_TAIL) if allow_head_degrade else remaining
        head_text = _heads(f.body,
                           target_tokens=min(allow, max(1, f.tokens - 1))
                           if allow > 0 else None)
        head_cost = max(2, tokencount.estimate(head_text))
        if allow_head_degrade and head_cost <= allow:
            result.fragments.append(LoadedFragment(
                fid=f.fid, kind=f.kind, heading=f.heading, text=head_text,
                tokens=head_cost, mode=RENDER_MODE_HEAD))
            used += head_cost
            result.degraded = True
            result.notes.append("片段 %s 降级为标题（节省 %d tokens）"
                                % (f.fid, max(0, f.tokens - head_cost)))
            continue

        # 连摘要都放不下：仅保留一行坐标，让读者知道有这么一节
        stub = "- _（%s 未装载，预算不足）_" % (f.heading or f.fid)
        stub_cost = max(2, tokencount.estimate(stub))
        if allow_head_degrade and stub_cost <= max(remaining, MIN_TAIL):
            result.fragments.append(LoadedFragment(
                fid=f.fid, kind=f.kind, heading=f.heading, text=stub,
                tokens=stub_cost, mode=RENDER_MODE_INDEX))
            used += stub_cost
            result.degraded = True
            continue

        result.dropped.append(f.fid)
        result.degraded = True

    result.tokens = used
    return result


# ---------------------------------------------------------------------------
# 高层入口
# ---------------------------------------------------------------------------

class Loader:
    """从 Store 装载。Store 可以是内存字典（测试）或真实 CAS。"""

    def __init__(self, store: Optional[PackStore] = None,
                 packs: Optional[Dict[str, Pack]] = None) -> None:
        self.store = store
        self._packs: Dict[str, Pack] = dict(packs or {})
        self.report = metrics.LoadReport()

    # -- 包管理 -----------------------------------------------------------

    def put(self, pack: Pack) -> str:
        self._packs[pack.pack_id] = pack
        if self.store is not None:
            return self.store.put(pack.to_dict())
        return ig.address_of(pack.to_dict())

    def get(self, pack_id: str) -> Optional[Pack]:
        if pack_id in self._packs:
            return self._packs[pack_id]
        return None

    def load_from_store(self, pack_id: str, addr: str) -> Optional[Pack]:
        if self.store is None:
            return None
        try:
            data = self.store.get(addr)
        except (StoreError, ig.Corruption):
            return None
        try:
            pack = Pack.from_dict(data)
        except PackError:
            return None
        self._packs[pack.pack_id] = pack
        return pack

    @property
    def pack_ids(self) -> List[str]:
        return sorted(self._packs)

    # -- 装载 -------------------------------------------------------------

    def load(self, pack_id: str, *, budget: Optional[int] = None,
             fragments: Optional[Sequence[str]] = None,
             expand_refs: bool = True, depth: int = 2,
             mode: str = RENDER_MODE_FULL,
             per_pack_budget: Optional[int] = None,
             index_tokens: Optional[int] = None) -> LoadResult:
        pack = self.get(pack_id)
        if pack is None:
            raise StoreError("未知包：%s" % pack_id)

        result = select(LoadResult(pack_id), budget, fragments=fragments,
                        pack=pack)
        if expand_refs:
            result = expand(result, self._packs, depth=depth, mode=mode,
                            per_pack_budget=per_pack_budget)
            # 展开会插入新内容，token 数必须重算 —— 保留 select 的估算值会
            # 让预算报告偏小，进而让上游误以为还有余量
            result.tokens = sum(f.tokens for f in result.fragments)

        self.report.record(
            pack,
            loaded_tokens=result.tokens,
            dropped_tokens=sum(
                f.tokens for f in pack.fragments
                if f.fid in set(result.dropped)),
            budget=result.budget,
            loaded_frags=len(result.fragments),
            dropped_frags=len(result.dropped),
            index_tokens=index_tokens,
            reason="budget" if result.degraded else "full",
            hit=not result.degraded,
        )
        return result

    def load_many(self, pack_ids: Iterable[str], *,
                  total_budget: int = 8000,
                  per_pack_max: Optional[int] = None) -> List[LoadResult]:
        """多个包共享一个总预算，按顺序分配到装不下为止。

        分配策略是「均分后保底」：先按剩余包数均分，任何一包装不满的
        余量回流给后面的包。这样不会出现「第一个包吃掉全部预算」。
        """
        ids = [p for p in pack_ids if self.get(p)]
        out: List[LoadResult] = []
        remaining = int(total_budget)
        for i, pid in enumerate(ids):
            left = len(ids) - i
            share = remaining // max(1, left)
            if per_pack_max is not None:
                share = min(share, per_pack_max)
            res = self.load(pid, budget=max(share, 0))
            remaining = max(0, remaining - res.tokens)
            out.append(res)
        return out

    # -- 渲染 -------------------------------------------------------------

    @staticmethod
    def render(result: LoadResult, *, with_meta: bool = False) -> str:
        parts: List[str] = []
        if with_meta:
            parts.append("> 📦 pack `%s` · %d 片段 · %d tokens%s" % (
                result.pack_id, len(result.fragments), result.tokens,
                " · ⚠️ 已降级" if result.degraded else ""))
        for f in result.fragments:
            if f.mode == RENDER_MODE_FULL:
                parts.append(f.text)
            else:
                parts.append(f.text + "\n\n_(已截断为标题)_")
        if result.dropped:
            parts.append("_(因预算未装载：%s)_" % "、".join(result.dropped))
        if result.unresolved:
            parts.append("_(未解析引用：%s)_" % "、".join(result.unresolved))
        return "\n\n".join(p for p in parts if p.strip())
