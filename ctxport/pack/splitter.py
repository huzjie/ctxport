# -*- coding: utf-8 -*-
"""把一份技能正文拆成 pack / fragment 两级。

拆分的核心判据只有一个：**能不能单独读懂**。

所以按二级标题（`## `）切，而不是按段落、行数或固定 token 窗口切。
理由：
  - 按行数切会把代码块、表格切成两半，装出来的上下文语法都坏了
  - 按 token 窗口切同理，而且片段的 id 会随内容长度漂移
  - 按二级标题切，和 SKILL.md 的实际写作习惯一致（一节 = 一个步骤）

标题的 kind 归类是启发式的，但规则要写死且可解释，不能用一个模型去猜 ——
猜错的时候用户不知道为什么这一节被当成「可丢」。
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Sequence, Tuple

from ..util import tokencount
from .model import (KIND_INDEX, KIND_MUST, KIND_OPTIONAL, KIND_REFERENCE,
                    Fragment, Pack, PackError)

_H2 = re.compile(r"^##\s+(.+?)\s*$")
_H1 = re.compile(r"^#\s+(.+?)\s*$")
_FENCE = re.compile(r"^\s{0,3}(```|~~~)")
_FRONTMATTER = re.compile(r"^---\s*$")


def strip_frontmatter(body: str) -> Tuple[str, str]:
    """剥离 YAML frontmatter，返回 (frontmatter, 正文)。

    **必须剥**。frontmatter 是给解析器读的元数据（triggers、priority），
    不是给模型读的上下文。把它留在正文里有两个实际后果：
      1. 每次装载都把 `triggers: [部署, deploy]` 这类索引信息又灌一遍，
         白白吃掉预算 —— 这部分本来已经在技能索引里了
      2. 第一个片段（入口片段，永远是 must）体积被撑大，
         must 占比被虚高，懒装载的收益直接消失

    第一版就是漏了这一步，实测两个技能 must 占比 90%，
    懒装载等于没做。
    """
    text = body or ""
    lines = text.splitlines()
    if not lines or not _FRONTMATTER.match(lines[0]):
        return "", text
    for i in range(1, len(lines)):
        if _FRONTMATTER.match(lines[i]):
            fm = "\n".join(lines[1:i])
            rest = "\n".join(lines[i + 1:])
            return fm.strip("\n"), rest.strip("\n")
    # 没有闭合的 --- ：不当作 frontmatter，避免把整篇正文吞掉
    return "", text


# ---------------------------------------------------------------------------
# kind 分类规则
# ---------------------------------------------------------------------------
# 每条规则是 (关键词列表, kind)。按顺序匹配，先中者胜。
# 「先中者胜」很重要：标题「安全约束与示例」既含约束也含示例，
# 必须是 must（约束优先），所以 must 的规则放在最前面。

_KIND_RULES: Sequence[Tuple[Tuple[str, ...], str]] = (
    (("前置", "prerequisite", "必须", "must", "约束", "constraint",
      "安全", "safety", "禁止", "红线", "不可"), KIND_MUST),
    (("输入", "input", "参数", "param", "配置", "config",
      "输出", "output", "格式", "format"), KIND_REFERENCE),
    (("步骤", "step", "流程", "flow", "做法", "how", "实现",
      "implement", "用法", "usage"), KIND_MUST),
    (("索引", "index", "目录", "toc", "清单", "一览"), KIND_INDEX),
    (("示例", "example", "样例", "sample", "延伸", "参考",
      "reference", "faq", "常见问题", "附录", "appendix",
      "注意", "notes", "背景", "background", "changelog",
      "变更", "历史"), KIND_OPTIONAL),
)

# 默认：没命中任何规则时按 reference 处理。
# 为什么不默认 optional：optional 意味着「预算不够直接扔」，
# 把没识别的正常内容扔了 = 技能悄悄失效。reference 至少会保留摘要。
_DEFAULT_KIND = KIND_REFERENCE


def classify(heading: str) -> str:
    """按标题文本判断 fragment 类型。"""
    low = (heading or "").lower()
    for keys, kind in _KIND_RULES:
        for k in keys:
            if k in low:
                return kind
    return _DEFAULT_KIND


_SEP_CHARS = " \t_-/·:：,，(（)）[]【】?？!！.。;；、"


def slugify(heading: str) -> str:
    """标题 -> 稳定 id。

    规则：ASCII 字母数字转小写保留，中文字符保留（它们是有效信息），
    分隔符统一压成单个 `-`，其余标点直接丢弃。

    为什么不用哈希：id 要出现在 `--explain` 输出和降级记录里给人看，
    一串十六进制对排障毫无帮助。
    """
    out: List[str] = []
    prev_dash = False
    for ch in (heading or "").strip():
        if ch.isalnum():
            out.append(ch.lower())
            prev_dash = False
        elif ch in _SEP_CHARS:
            if not prev_dash and out:
                out.append("-")
                prev_dash = True
        # 其它标点直接丢弃
    s = "".join(out).strip("-")
    s = re.sub(r"-{2,}", "-", s)
    return s or "section"


# ---------------------------------------------------------------------------
# 切分
# ---------------------------------------------------------------------------

def split_sections(body: str) -> List[Tuple[str, str]]:
    """按二级标题切分，返回 [(heading, body)]。第一个元素 heading 可能为空。

    三件必须处理对的事：
      1. 代码块里的 `## ` 不是标题（很多人会在示例里写 markdown）
      2. 一级标题不算切分点，它是整篇的标题
      3. 三反引号/波浪线围栏都要认，且围栏内部原样保留
    """
    lines = (body or "").splitlines()
    sections: List[Tuple[str, List[str]]] = []
    cur_head = ""
    cur_buf: List[str] = []
    in_fence = False
    fence_mark = ""
    h1_seen = False

    for line in lines:
        fm = _FENCE.match(line)
        if fm:
            mark = fm.group(1)
            if not in_fence:
                in_fence = True
                fence_mark = mark
            elif mark == fence_mark:
                in_fence = False
                fence_mark = ""
            cur_buf.append(line)
            continue

        if not in_fence:
            m = _H2.match(line)
            if m:
                sections.append((cur_head, cur_buf))
                cur_head = m.group(1).strip()
                cur_buf = []
                continue
            if not h1_seen and _H1.match(line):
                h1_seen = True
                # 一级标题并入首个片段，不单独成段
                cur_buf.append(line)
                continue
        cur_buf.append(line)

    sections.append((cur_head, cur_buf))

    out: List[Tuple[str, str]] = []
    for head, buf in sections:
        text = "\n".join(buf).strip("\n")
        if not text.strip() and not head:
            continue
        out.append((head, text))
    return out


def _dedupe_ids(headings: List[str]) -> List[str]:
    """同名标题加序号后缀，保证 id 唯一且稳定。"""
    seen: Dict[str, int] = {}
    out: List[str] = []
    for h in headings:
        base = slugify(h) if h else "overview"
        n = seen.get(base, 0)
        seen[base] = n + 1
        out.append(base if n == 0 else "%s-%d" % (base, n + 1))
    return out


def split_skill(skill_id: str, body: str, *,
                entry: Optional[str] = None,
                meta: Optional[Dict[str, object]] = None,
                keep_frontmatter: bool = False) -> Pack:
    """把技能正文拆成 Pack。

    entry 缺省取第一个 fragment —— 通常是 `# 标题` 那段前言，
    它承担「这个技能是干什么的」，永远必须装载。
    """
    if not (body or "").strip():
        raise PackError("技能 %s 正文为空，无法切分" % skill_id)

    front, text = strip_frontmatter(body)
    if not text.strip():
        raise PackError("技能 %s 剥离 frontmatter 后正文为空" % skill_id)

    pack_meta = dict(meta or {})
    if front:
        pack_meta.setdefault("frontmatter", front)
        pack_meta.setdefault("has_frontmatter", True)

    sections = split_sections(text)
    if not sections:
        raise PackError("技能 %s 未切出任何片段" % skill_id)

    ids = _dedupe_ids([h for h, _ in sections])
    frags: List[Fragment] = []
    for idx, (head, txt) in enumerate(sections):
        kind = KIND_MUST if idx == 0 else classify(head)
        tokens = tokencount.estimate(txt)
        frags.append(Fragment(
            fid=ids[idx],
            kind=kind,
            heading=head or (skill_id + " 概览"),
            body=txt,
            tokens=tokens,
            order=idx,
            # 首个片段是入口，永远必须装
            optional=(kind == KIND_OPTIONAL),
        ))

    # 入口片段强制升为 must：没有它，后面所有片段都没有上下文
    frags[0].kind = KIND_MUST

    return Pack(
        pack_id=skill_id,
        skill=skill_id,
        entry=entry or ids[0],
        fragments=frags,
        meta=pack_meta,
    )


def rebalance(pack: Pack, max_must_ratio: float = 0.75) -> Pack:
    """把 must 占比压到阈值以下。

    为什么会需要这个：技能作者倾向于把什么都写成「必须」，
    结果 must 占比 90%，懒装载就完全无效了 —— 反正全都要装。
    这里把「排在后面、又没明显约束词的」must 降级为 reference，
    保证懒装载的收益不被业务写法吃掉。

    **改完 kind 必须重算指纹**。包指纹里含每个 fragment 的 kind，
    改了不改指纹，`Pack.validate()` 会立刻报「指纹不一致」，
    而 CAS 会用旧地址存新内容 —— 这是最隐蔽的一类错误。
    """
    musts = [f for f in pack.ordered if f.kind == KIND_MUST]
    if not musts or len(pack.fragments) <= 1:
        return pack
    total = sum(f.tokens for f in pack.fragments) or 1
    must_tokens = sum(f.tokens for f in musts)
    if must_tokens / total <= max_must_ratio:
        return pack

    keep_budget = int(total * max_must_ratio)
    used = 0
    changed = False
    for f in musts:
        # 第一个片段（入口）无论多大都保留
        if f is musts[0] or used + f.tokens <= keep_budget:
            used += f.tokens
        else:
            f.kind = KIND_REFERENCE
            changed = True
    if changed:
        pack.fingerprint = ""      # 触发重算
        pack.fingerprint = pack.compute_fingerprint()
    return pack


def stats(pack: Pack) -> Dict[str, object]:
    by_kind: Dict[str, Dict[str, int]] = {}
    for f in pack.fragments:
        slot = by_kind.setdefault(f.kind, {"count": 0, "tokens": 0})
        slot["count"] += 1
        slot["tokens"] += f.tokens
    return {
        "pack_id": pack.pack_id,
        "fragments": len(pack.fragments),
        "tokens": pack.tokens,
        "by_kind": by_kind,
        "must_ratio": round(
            (by_kind.get(KIND_MUST, {}).get("tokens", 0) / pack.tokens)
            if pack.tokens else 0.0, 3),
    }
