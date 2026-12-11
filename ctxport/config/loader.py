"""配置文件的发现与加载编排。

查找顺序（第一个命中即止）：
    --config 显式路径
    $CTXPORT_CONFIG
    <root>/ctxport.yaml
    <root>/ctxport.yml
    <root>/.ctxport/config.yaml
    <root>/pyproject.toml 里的 [tool.ctxport]（只取 presence，不解析 TOML）

不实现 TOML 解析：这是「宁可留白让你显式指定」的取舍，
比半吊子解析一个 TOML 子集更不容易出错。
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from ctxport.config import merge as M
from ctxport.config.schema import validate
from ctxport.errors import ConfigNotFound, ConfigSchemaError
from ctxport.util import paths, yamlite

CANDIDATES = ("ctxport.yaml", "ctxport.yml", "ctxport.json",
              ".ctxport/config.yaml", ".ctxport/config.yml")


class LoadedConfig:
    __slots__ = ("data", "sources", "root")

    def __init__(self, data: Dict[str, Any], sources: List[str],
                 root: str) -> None:
        self.data = data
        self.sources = sources
        self.root = root

    def __repr__(self) -> str:      # pragma: no cover
        return "<LoadedConfig sources=%s>" % (self.sources,)


def find_config(root: str) -> Optional[str]:
    for name in CANDIDATES:
        p = os.path.join(root, name)
        if os.path.isfile(p):
            return p
    return None


def load(root: str, explicit: Optional[str] = None,
         profile: Optional[str] = None,
         cli_overrides: Optional[Dict[str, Any]] = None) -> LoadedConfig:
    """加载并校验配置。"""
    sources: List[str] = []

    path = explicit or os.environ.get("CTXPORT_CONFIG") or find_config(root)
    raw: Dict[str, Any] = {}
    if path:
        if not os.path.isfile(path):
            raise ConfigNotFound("配置文件不存在: %s" % path, path=path)
        raw = _read(path)
        sources.append(path)
    else:
        sources.append("<defaults>")

    cfg = validate(raw, source=path or "defaults")

    if profile:
        cfg = _apply_profile(cfg, profile, path or "defaults")
        sources.append("profile:%s" % profile)

    if cli_overrides:
        cfg = M.deep_merge(cfg, cli_overrides)
        sources.append("<cli>")

    return LoadedConfig(cfg, sources, root)


def _read(path: str) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    ext = paths.split_ext(path)[1]
    if ext == ".json":
        from ctxport.util import jsonx
        data = jsonx.loads(text)
    else:
        data = yamlite.parse(text)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigSchemaError("配置文件根节点必须是 object", source=path)
    return data


def _apply_profile(cfg: Dict[str, Any], name: str,
                   source: str) -> Dict[str, Any]:
    from ctxport.config.schema import resolve_profile
    merged = resolve_profile(cfg, name, source)
    # profile 覆盖后要重新校验（比如它可能把 strategy 写成非法值）
    return validate(merged, source="%s+profile:%s" % (source, name))


def load_presets(preset_dir: str) -> Dict[str, Dict[str, Any]]:
    """读 configs/presets/*.yaml，返回 name -> raw config。"""
    out: Dict[str, Dict[str, Any]] = {}
    if not os.path.isdir(preset_dir):
        return out
    for name in sorted(os.listdir(preset_dir)):
        if not name.endswith((".yaml", ".yml")):
            continue
        p = os.path.join(preset_dir, name)
        try:
            data = _read(p)
        except Exception as exc:                # noqa: BLE001
            raise ConfigSchemaError("预设读取失败: %s (%s)" % (name, exc),
                                    path=p) from None
        if isinstance(data, dict):
            out[paths.stem_of(name)] = data
    return out


def check_refs(cfg: Dict[str, Any], exist_paths: List[str]) -> List[str]:
    """配置里引用的文件路径必须存在。

    tools.sources 写了一个不存在的 mcp.json，程序会「成功地加载到 0 个工具」，
    然后模型因为没工具可用开始瞎编。这类失败必须在编译期拦住。
    """
    problems: List[str] = []
    for i, src in enumerate(cfg["tools"]["sources"]):
        p = src["path"]
        if not any(_same(p, e) for e in exist_paths):
            problems.append("tools.sources[%d].path 不存在: %s" % (i, p))
    return problems


def _same(a: str, b: str) -> bool:
    return paths.normalize(a) == paths.normalize(b)


def diff_report(base: Dict[str, Any], merged: Dict[str, Any]) -> List[str]:
    out = []
    for key, old, new in M.diff(base, merged):
        out.append("%-40s %r -> %r" % (key, old, new))
    return out
