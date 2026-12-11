"""显式清单。

自动扫描的盲区是「我就是要只装这几个」——扫描会把整棵树的
AGENTS.md 都捡到，预算不够时排序结果可能不是你想要的。

清单文件 `ctxport.manifest.json` 可以：
  - 指定 skills 白名单 / 黑名单
  - 给 skill 打标（tag），供触发匹配用
  - 声明能力由谁提供

清单是**叠加**在扫描之上的，不是替代：
扫描负责「有什么」，清单负责「怎么归类、哪些必装」。
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from ctxport.errors import ConfigSchemaError
from ctxport.util import jsonx, paths

MANIFEST_NAMES = ("ctxport.manifest.json", ".ctxport/manifest.json",
                  "ctxport.manifest.jsonc")

ALLOWED_KEYS = {
    "version", "skills", "agents", "tools", "capabilities", "tags", "meta",
}


class ManifestData:
    __slots__ = ("skills", "agents", "tools", "capabilities", "tags", "meta",
                 "source")

    def __init__(self) -> None:
        self.skills: Dict[str, Dict[str, Any]] = {}
        self.agents: Dict[str, Dict[str, Any]] = {}
        self.tools: Dict[str, Any] = {}
        self.capabilities: Dict[str, List[str]] = {}
        self.tags: Dict[str, List[str]] = {}
        self.meta: Dict[str, Any] = {}
        self.source = ""

    def tag_of(self, skill_id: str) -> List[str]:
        base = list(self.tags.get(skill_id) or [])
        extra = (self.skills.get(skill_id) or {}).get("tags") or []
        return sorted(set([str(t) for t in base] + [str(t) for t in extra]))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "skills": self.skills,
            "capabilities": {k: sorted(v) for k, v in
                             sorted(self.capabilities.items())},
            "tags": self.tags,
        }


def find(root: str) -> Optional[str]:
    for name in MANIFEST_NAMES:
        p = os.path.join(root, name)
        if os.path.isfile(p):
            return p
    return None


def load(root: str) -> ManifestData:
    """读取清单；不存在时返回空清单（合法状态）。"""
    data = ManifestData()
    path = find(root)
    if not path:
        return data

    try:
        raw = jsonx.load(path)
    except Exception as exc:                    # noqa: BLE001
        raise ConfigSchemaError("清单解析失败: %s" % exc, path=path) from None

    if raw is None:
        return data
    if not isinstance(raw, dict):
        raise ConfigSchemaError("清单根节点必须是 object", path=path)

    unknown = sorted(set(raw) - ALLOWED_KEYS)
    if unknown:
        raise ConfigSchemaError("清单含未知键: %s" % ", ".join(unknown),
                                path=path)

    data.source = paths.relpath(root, path)
    data.skills = _index_by_id(raw.get("skills"), "skills", path)
    data.agents = _index_by_id(raw.get("agents"), "agents", path)
    data.tools = jsonx.ensure_map(raw.get("tools"), "manifest.tools")
    data.meta = jsonx.ensure_map(raw.get("meta"), "manifest.meta")

    caps = jsonx.ensure_map(raw.get("capabilities"), "manifest.capabilities")
    for name, owners in caps.items():
        items = owners if isinstance(owners, list) else [owners]
        data.capabilities[str(name)] = [str(x) for x in items]

    tags = jsonx.ensure_map(raw.get("tags"), "manifest.tags")
    for name, ts in tags.items():
        items = ts if isinstance(ts, list) else [ts]
        data.tags[str(name)] = [str(x) for x in items]

    return data


def _index_by_id(value: Any, field: str,
                 source: str) -> Dict[str, Dict[str, Any]]:
    """清单里的 skills/agents 支持两种写法：
        {"alpha": {"tags": [...]}}      以 id 为键
        [{"id": "alpha", ...}]          数组
    """
    out: Dict[str, Dict[str, Any]] = {}
    if value is None:
        return out
    if isinstance(value, dict):
        for k, v in value.items():
            item = jsonx.ensure_map(v, "manifest.%s.%s" % (field, k))
            out[str(k)] = item
        return out
    if isinstance(value, list):
        for i, item in enumerate(value):
            if not isinstance(item, dict):
                raise ConfigSchemaError("manifest.%s[%d] 应为 object"
                                        % (field, i), path=source)
            ident = item.get("id") or item.get("name")
            if not ident:
                raise ConfigSchemaError("manifest.%s[%d] 缺少 id" % (field, i),
                                        path=source)
            out[str(ident)] = {k: v for k, v in item.items()
                               if k not in ("id", "name")}
        return out
    raise ConfigSchemaError("manifest.%s 应为 object 或 array" % field,
                            path=source)


def provided_capabilities(m: ManifestData,
                          skill_caps: Dict[str, List[str]]) -> Dict[str, List[str]]:
    """合并「清单声明」与「skill 自述」的能力提供方。"""
    out: Dict[str, List[str]] = {}
    for cap, owners in m.capabilities.items():
        out.setdefault(cap, []).extend(owners)
    for skill_id, caps in skill_caps.items():
        for cap in caps:
            out.setdefault(cap, []).append(skill_id)
    for cap in out:
        out[cap] = sorted(set(out[cap]))
    return out


def whitelist(m: ManifestData) -> Optional[List[str]]:
    """若清单里 skills.include 非空，则只装这些。"""
    inc = (m.tools or {}).get("skills_include")
    if isinstance(inc, list) and inc:
        return [str(x) for x in inc]
    for ident, item in m.skills.items():
        if item.get("include_only"):
            return None
    return None


def exclude_set(m: ManifestData) -> List[str]:
    out: List[str] = []
    for ident, item in m.skills.items():
        if item.get("disabled") or item.get("exclude"):
            out.append(ident)
    raw = (m.tools or {}).get("skills_exclude")
    if isinstance(raw, list):
        out.extend(str(x) for x in raw)
    return sorted(set(out))
