# -*- coding: utf-8 -*-
"""上下文包的数据模型。

设计约束（写在最前面，因为后面每个决定都从这里推出来）：

1. **不可变**。一个 pack 一旦生成，任何字段都不再改。改 = 生成新 pack。
   这样 store 才能用「内容指纹」当主键，缓存才敢跨进程复用。
2. **可序列化到纯 JSON**。不带任何 Python 特有类型（无 set、无 Path、
   无 datetime）。落盘、跨语言、进 git 都不会出意外。
3. **不存绝对路径**。包里只存相对工作区根的路径。同一份 pack 在
   Windows / macOS / Linux 的 CI 上指纹必须一致，否则缓存永远命中不了。
4. **fragment 有稳定 id**。id 由「章节标题归一化」得出，不由行号得出。
   行号会随前面内容增删而漂移，标题不会。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..util import hashing

# fragment 的类型。这个分类决定了它在装载时的默认处置：
# 预算不够时先丢什么、什么绝对不能丢。
KIND_MUST = "must"            # 必须完整装载（前置条件、安全约束）
KIND_REFERENCE = "reference"  # 可摘要（参考细节、API 列表）
KIND_OPTIONAL = "optional"    # 可整段丢弃（示例、延伸阅读）
KIND_INDEX = "index"          # 只能装标题（索引、目录）

_ALL_KINDS = (KIND_MUST, KIND_REFERENCE, KIND_OPTIONAL, KIND_INDEX)

# 这些 kind 在预算收紧时的丢弃顺序（先丢前面的）
DROP_ORDER = (KIND_OPTIONAL, KIND_REFERENCE, KIND_INDEX)


class PackError(ValueError):
    """包结构不合法。"""


class Fragment:
    """技能正文里的一个可独立装载的片段。

    片段的边界由二级标题（`## `）决定。这不是随意的：
    SKILL.md 的写作惯例就是二级标题切步骤，所以按它切能自然得到
    「一段能独立看懂的内容」。按段落切会把一句话切开，按行数切会把
    代码块切开 —— 两者都会让装载出来的上下文变成没法读的碎片。
    """

    __slots__ = ("fid", "kind", "heading", "body", "tokens", "order",
                 "requires", "optional")

    def __init__(self, fid: str, kind: str, heading: str, body: str,
                 tokens: int, order: int,
                 requires: Optional[List[str]] = None,
                 optional: bool = False) -> None:
        if kind not in _ALL_KINDS:
            raise PackError("未知 fragment kind: %r" % (kind,))
        self.fid = fid
        self.kind = kind
        self.heading = heading
        self.body = body
        self.tokens = int(tokens)
        self.order = int(order)
        self.requires = list(requires or [])
        self.optional = bool(optional)

    # -- 序列化 -----------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.fid,
            "kind": self.kind,
            "heading": self.heading,
            "body": self.body,
            "tokens": self.tokens,
            "order": self.order,
            "requires": list(self.requires),
            "optional": self.optional,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Fragment":
        try:
            return cls(
                fid=str(data["id"]),
                kind=str(data["kind"]),
                heading=str(data.get("heading", "")),
                body=str(data.get("body", "")),
                tokens=int(data.get("tokens", 0)),
                order=int(data.get("order", 0)),
                requires=[str(x) for x in (data.get("requires") or [])],
                optional=bool(data.get("optional", False)),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise PackError("fragment 反序列化失败: %s" % exc)

    @property
    def digest(self) -> str:
        """片段级指纹，用于跨版本比较「这一段到底变没变」。"""
        return hashing.short(hashing.fold(self.kind, self.heading, self.body))

    def __repr__(self) -> str:  # pragma: no cover
        return "<Fragment %s %s %dt>" % (self.fid, self.kind, self.tokens)


class Pack:
    """一个技能的完整上下文包。"""

    SCHEMA = "ctxport.pack/1"

    __slots__ = ("pack_id", "skill", "entry", "fragments", "meta",
                 "fingerprint", "_sorted")

    def __init__(self, pack_id: str, skill: str, entry: str,
                 fragments: Iterable[Fragment],
                 meta: Optional[Dict[str, Any]] = None,
                 fingerprint: str = "") -> None:
        self.pack_id = pack_id
        self.skill = skill
        self.entry = entry
        self.fragments: List[Fragment] = list(fragments)
        self.meta = dict(meta or {})
        # _sorted 必须在算指纹之前就位：compute_fingerprint -> ordered 会读它
        self._sorted: Optional[List[Fragment]] = None
        self.fingerprint = fingerprint or self.compute_fingerprint()

    # -- 派生视图 ---------------------------------------------------------

    @property
    def ordered(self) -> List[Fragment]:
        if self._sorted is None:
            self._sorted = sorted(self.fragments, key=lambda f: (f.order, f.fid))
        return self._sorted

    @property
    def tokens(self) -> int:
        return sum(f.tokens for f in self.fragments)

    @property
    def body_tokens(self) -> int:
        """不含必须片段的核心正文体积 —— 这是「懒装载能省多少」的分母。"""
        return sum(f.tokens for f in self.fragments if f.kind != KIND_MUST)

    def by_id(self) -> Dict[str, Fragment]:
        return {f.fid: f for f in self.fragments}

    def find(self, fid: str) -> Optional[Fragment]:
        for f in self.fragments:
            if f.fid == fid:
                return f
        return None

    def of_kind(self, kind: str) -> List[Fragment]:
        return [f for f in self.ordered if f.kind == kind]

    def droppable(self) -> List[Fragment]:
        """按丢弃优先级返回可丢片段。"""
        out: List[Fragment] = []
        for kind in DROP_ORDER:
            out.extend(self.of_kind(kind))
        return out

    def required(self) -> List[Fragment]:
        return self.of_kind(KIND_MUST)

    # -- 指纹 -------------------------------------------------------------

    def compute_fingerprint(self) -> str:
        """包指纹只依赖「内容」，不依赖存储位置与生成时间。

        为什么不含 meta 里的 created_at：同一个技能在两台机器上各跑一次，
        内容一样但时间不一样。若把时间算进指纹，缓存命中率直接掉到 0。
        meta 里只有 `declared_*` 这类由源文件决定的字段才参与。
        """
        parts: List[object] = [self.SCHEMA, self.pack_id, self.skill,
                               self.entry, str(len(self.fragments))]
        for f in self.ordered:
            parts.append(f.fid)
            parts.append(f.kind)
            parts.append(f.digest)
        return hashing.fold_short(*parts)

    # -- 序列化 -----------------------------------------------------------

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema": self.SCHEMA,
            "pack_id": self.pack_id,
            "skill": self.skill,
            "entry": self.entry,
            "fingerprint": self.fingerprint,
            "tokens": self.tokens,
            "fragments": [f.to_dict() for f in self.ordered],
            "meta": dict(self.meta),
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Pack":
        schema = data.get("schema")
        if schema != cls.SCHEMA:
            raise PackError("不认识的 pack schema: %r（期望 %r）"
                            % (schema, cls.SCHEMA))
        frags = [Fragment.from_dict(f) for f in (data.get("fragments") or [])]
        if not frags:
            raise PackError("pack %r 没有任何 fragment" % data.get("pack_id"))
        return cls(
            pack_id=str(data["pack_id"]),
            skill=str(data.get("skill", data["pack_id"])),
            entry=str(data.get("entry", "")),
            fragments=frags,
            meta=dict(data.get("meta") or {}),
            fingerprint=str(data.get("fingerprint", "")),
        )

    # -- 校验 -------------------------------------------------------------

    def validate(self) -> List[str]:
        """返回问题列表。空列表 = 合法。

        刻意不抛异常：校验结果要能一次性全部报给用户，
        抛异常会让用户改一个错跑一次，体验很差。
        """
        problems: List[str] = []
        if not self.pack_id:
            problems.append("pack_id 为空")
        if not self.entry:
            problems.append("entry 为空（装载时无法定位主片段）")
        seen: Dict[str, int] = {}
        for f in self.fragments:
            seen[f.fid] = seen.get(f.fid, 0) + 1
            if not f.fid:
                problems.append("存在空 id 的 fragment")
            if f.tokens < 0:
                problems.append("fragment %s 的 token 数为负" % f.fid)
        for fid, n in sorted(seen.items()):
            if n > 1:
                problems.append("fragment id 重复 %d 次：%s" % (n, fid))
        if self.entry and self.entry not in seen:
            problems.append("entry 指向不存在的 fragment：%s" % self.entry)
        # requires 必须指向存在的 fragment，否则装载时会静默少一段
        for f in self.fragments:
            for req in f.requires:
                if req not in seen:
                    problems.append("fragment %s 依赖不存在的 %s"
                                    % (f.fid, req))
        if self.fingerprint != self.compute_fingerprint():
            problems.append("指纹不一致（内容被改过但未重算指纹）")
        return problems

    def __repr__(self) -> str:  # pragma: no cover
        return "<Pack %s frags=%d tokens=%d>" % (
            self.pack_id, len(self.fragments), self.tokens)


class WorkspaceManifest:
    """整个工作区的包清单：pack_id -> 指纹 + 定位信息。

    单独一个文件而不是每个 pack 一个目录，是为了让「哪些包变了」
    能一次读出来。上千个包时逐个 stat 是 O(n) 次磁盘 IO，
    读一个清单只要一次。
    """

    SCHEMA = "ctxport.pack-manifest/1"

    def __init__(self) -> None:
        self.entries: Dict[str, Dict[str, Any]] = {}

    def put(self, pack: Pack, *, shard: str = "") -> None:
        self.entries[pack.pack_id] = {
            "fingerprint": pack.fingerprint,
            "tokens": pack.tokens,
            "fragments": len(pack.fragments),
            "skill": pack.skill,
            "shard": shard or integrity_shard(pack.fingerprint),
        }

    def get(self, pack_id: str) -> Optional[Dict[str, Any]]:
        return self.entries.get(pack_id)

    def remove(self, pack_id: str) -> bool:
        return self.entries.pop(pack_id, None) is not None

    def same(self, pack: Pack) -> bool:
        cur = self.entries.get(pack.pack_id)
        return bool(cur) and cur.get("fingerprint") == pack.fingerprint

    def changed(self, packs: Iterable[Pack]) -> List[Pack]:
        return [p for p in packs if not self.same(p)]

    def to_dict(self) -> Dict[str, Any]:
        return {"schema": self.SCHEMA,
                "entries": {k: dict(v) for k, v in sorted(self.entries.items())}}

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WorkspaceManifest":
        if data.get("schema") != cls.SCHEMA:
            raise PackError("不认识的 manifest schema: %r"
                            % (data.get("schema"),))
        m = cls()
        m.entries = {k: dict(v) for k, v in (data.get("entries") or {}).items()}
        return m

    @classmethod
    def load(cls, path: str) -> "WorkspaceManifest":
        import json
        import os
        if not os.path.isfile(path):
            return cls()
        with open(path, encoding="utf-8") as f:
            return cls.from_dict(json.load(f))

    def save(self, path: str) -> None:
        import json
        import os
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2,
                      sort_keys=True)
            f.write("\n")
        os.replace(tmp, path)

    def __len__(self) -> int:
        return len(self.entries)

    def __iter__(self):
        return iter(sorted(self.entries.items()))


def integrity_shard(fingerprint: str) -> str:
    """把指纹映射到两级目录（前 2 位 / 次 2 位），**固定用正斜杠**。

    两条约定，都要写死在这里而不是散落各处：

    1. 分隔符永远是 `/`。用 os.path.join 会让同一份清单在 Windows 上
       写成 `ba\\8c\\…`、在 Linux 上写成 `ba/8c/…`，跨平台比对全失败。
       清单是跨平台共享的产物，不能带平台特性。
    2. 只存前缀，不存完整路径。完整路径已经在 entries[pid]["addr"] 里，
       再存一遍就是两个真相源 —— 迟早不一致。
    """
    fp = fingerprint or "0000"
    return "%s/%s" % (fp[:2], fp[2:4])


def token_budget_split(pack: Pack, budget: int) -> Tuple[List[Fragment],
                                                        List[Fragment]]:
    """按预算把片段分成「装 / 不装」两堆。

    规则很硬：
      - must 片段无条件装（超预算就超，宁可爆也不丢安全约束）
      - 其余按 order 顺序装，装不下就停
      - 任何一个被丢掉的片段都必须在返回的第二堆里，调用方据此写降级记录
    """
    keep: List[Fragment] = []
    drop: List[Fragment] = []
    used = 0
    budget = max(0, int(budget))
    for f in pack.ordered:
        if f.kind == KIND_MUST:
            keep.append(f)
            used += f.tokens
            continue
        if used + f.tokens <= budget:
            keep.append(f)
            used += f.tokens
        else:
            drop.append(f)
    return keep, drop
