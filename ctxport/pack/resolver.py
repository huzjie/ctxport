# -*- coding: utf-8 -*-
"""包别名系统：`deploy@v2` / `k8s` / `部署` 都指向同一个包。

为什么需要别名：包 id 来自目录名，目录名受限于文件系统（不能有空格、
大小写敏感与否因平台而异、中文路径在 CI 上偶尔出事）。所以真实工程里
总会出现「我想用 `k8s` 引用那个叫 `rollout-kubernetes-cluster` 的包」。

别名带来的唯一风险是**歧义**。这里的原则：

    歧义必须报错，不能按「第一个命中」处理。

按顺序取第一个在 demo 里看起来最省事，但在真实仓库里会变成
「昨天还能跑今天突然指向另一个包」的悬案。所以解析失败就给候选列表。
"""

from __future__ import annotations

import re
from typing import Dict, Iterable, List, Optional

_VERSIONED = re.compile(r"^(?P<base>[^@]+)@(?P<ver>[A-Za-z0-9._-]+)$")


class AliasError(ValueError):
    """别名歧义或非法。"""


class AliasTable:
    """pack_id -> 别名集合的双向表。"""

    def __init__(self) -> None:
        self._fwd: Dict[str, List[str]] = {}      # pack_id -> aliases
        self._rev: Dict[str, List[str]] = {}      # alias   -> pack_ids

    # -- 构建 -------------------------------------------------------------

    def add(self, pack_id: str, aliases: Iterable[str]) -> None:
        # 包自身必须注册进表里，否则 `_all_pack_ids()` 是空的，
        # 精确命中永远失败 —— 第一版就漏了这一行，所有 resolve 全报找不到。
        self._fwd.setdefault(pack_id, [])
        for raw in aliases:
            alias = (raw or "").strip().lower()
            if not alias:
                continue
            if alias == pack_id.lower():
                continue
            buckets = self._fwd.setdefault(pack_id, [])
            if alias not in buckets:
                buckets.append(alias)
            rev = self._rev.setdefault(alias, [])
            if pack_id not in rev:
                rev.append(pack_id)

    def from_packs(self, packs: Iterable) -> "AliasTable":
        for p in packs:
            meta = getattr(p, "meta", {}) or {}
            alias = list(meta.get("aliases") or [])

            # 自动别名必须从「源路径」推，不能从 pack_id 推。
            # pack_id 通常是一段没有分隔符的短名（`incident-postmortem`），
            # 对它做 split 只会得到它自己，一条别名都生不出来。
            # 真正的层级信息在 meta["source"]，形如 `skills/deploy/v2/SKILL.md`。
            #
            # 只取**直接父目录**，不取全部祖先目录。原因是分类目录
            # （`skills`、`plugins`、`agents`）是所有包共用的，
            # 拿它当别名等于给每个包都挂一个必冲突的别名 ——
            # 第一版取全部祖先，`aliases` 检查立刻报 7 个包冲突。
            src = str(meta.get("source") or "")
            segs = [s for s in re.split(r"[/\\:]", src) if s and s != "SKILL.md"]
            pid = getattr(p, "pack_id", "")
            if segs:
                alias.append(segs[-1])

            # 同时支持 `ns:name` 这种带命名空间的 pack_id
            ns_parts = [s for s in re.split(r"[/:]", pid) if s]
            if len(ns_parts) > 1:
                alias.append(ns_parts[0])
                alias.append(ns_parts[-1])

            # `incident-postmortem` 的后缀 `postmortem` 也是常用简称。
            # 只取**最后一个连字符段**，不取任意子串 ——
            # 取任意子串会让 `sql-index-review` 同时生成 `index`、`sql`，
            # 而这两个词会和别的包撞车，制造一堆无意义的歧义。
            kebab = [s for s in pid.split("-") if s]
            if len(kebab) > 1:
                alias.append(kebab[-1])
            self.add(pid, alias)
        return self

    # -- 查询 -------------------------------------------------------------

    def aliases_of(self, pack_id: str) -> List[str]:
        return sorted(self._fwd.get(pack_id, []))

    def resolve(self, name: str) -> str:
        """名字 -> 唯一 pack_id。歧义抛 AliasError。"""
        key = (name or "").strip()
        if not key:
            raise AliasError("空名字")

        # 1. 精确命中
        if key in self._all_pack_ids():
            return key

        low = key.lower()
        # 2. 带版本后缀
        m = _VERSIONED.match(key)
        if m:
            base = m.group("base").lower()
            ver = m.group("ver").lower()
            hits = [p for p in self._rev.get(base, [])
                    if p.lower().endswith("@" + ver) or ver in p.lower()]
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                raise AliasError("版本别名 %r 有歧义：%s"
                                 % (key, ", ".join(sorted(hits))))

        # 3. 别名
        hits = self._rev.get(low, [])
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise AliasError("别名 %r 有歧义，候选：%s。"
                             "请改用完整 pack_id 或补一条精确别名。"
                             % (key, ", ".join(sorted(hits))))

        # 4. 前缀匹配（只在唯一时接受）
        pref = sorted({p for p in self._all_pack_ids()
                       if p.lower().startswith(low)})
        if len(pref) == 1:
            return pref[0]
        if len(pref) > 1:
            raise AliasError("前缀 %r 匹配到多个包：%s"
                             % (key, ", ".join(pref)))
        raise AliasError("找不到包或别名：%r" % key)

    def try_resolve(self, name: str) -> Optional[str]:
        try:
            return self.resolve(name)
        except AliasError:
            return None

    def _all_pack_ids(self) -> List[str]:
        return sorted(self._fwd)

    # -- 序列化 -----------------------------------------------------------

    def to_dict(self) -> Dict[str, List[str]]:
        return {k: sorted(v) for k, v in sorted(self._fwd.items())}

    def collisions(self) -> Dict[str, List[str]]:
        """返回所有歧义别名，用于 `pack doctor` 提前报出来。"""
        return {a: sorted(ps) for a, ps in sorted(self._rev.items())
                if len(ps) > 1}


def normalize_fragment(frag: str) -> str:
    """片段引用归一化：`#Step 1` 与 `step-1` 视为同一个。"""
    s = (frag or "").strip().lstrip("#").strip()
    s = re.sub(r"[\s_:：·/]+", "-", s)
    s = re.sub(r"-{2,}", "-", s)
    return s.strip("-").lower()


def split_target(target: str) -> tuple:
    """`pack#frag` -> (pack, frag)。"""
    if "#" in target:
        a, b = target.split("#", 1)
        return a.strip(), b.strip()
    return target.strip(), ""
