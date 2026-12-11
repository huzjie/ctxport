"""配置结构定义与校验。

之所以要一个「显式 schema」而不是随手 `.get("x", default)`：
上下文装载的绝大多数事故不是崩，而是**配置写错了、程序按默认值跑了**。
所以这里的原则是：认不出来的键 → 报错（带「你是不是想写 X」提示），
类型不对 → 报错，引用不存在 → 报错。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ctxport.config import merge as M
from ctxport.errors import ConfigRefError, ConfigSchemaError
from ctxport.util import jsonschema_lite as jsl

# 顶层允许的键。写错一个字母就要立刻报出来。
TOP_KEYS = {
    "version", "workspace", "budget", "layers", "skills", "tools",
    "agents", "templates", "capabilities", "output", "cache",
    "telemetry", "profiles", "rules",
}

DEFAULT_PROFILE_ORDER = ["base", "coding", "review", "ops"]


def load_defaults() -> Dict[str, Any]:
    """内置默认值。与 configs/defaults.yaml 保持一致，那份是给人读的。"""
    return {
        "version": 1,
        "workspace": {
            "root": ".",
            "cwd": ".",
            "ignore_dirs": [".git", "node_modules", "__pycache__", ".venv",
                            "venv", "dist", "build", ".mypy_cache",
                            ".pytest_cache", "target", ".idea"],
            "ignore_globs": ["**/*.pyc", "**/*.min.js", "**/*.map",
                             "**/package-lock.json", "**/*.lock"],
            "max_file_bytes": 262144,
            "respect_gitignore": True,
        },
        "budget": {
            "total": 60000,
            "unit": "tokens",
            "reserve": {"system": 2000, "tools": 8000, "output": 4000},
            "hard_cap_ratio": 0.98,
            "strategy": "shrink-flex",   # fail | shrink-flex | shrink-all
            "min_shrink_lines": 3,
        },
        "layers": ["agents", "skills", "tools", "files"],
        "skills": {
            "mode": "index",             # index | full | none
            "max_index_entries": 80,
            "auto_include": ["always_apply"],
            "dependency_depth": 2,
            "trigger_match": "keyword",
            "index_detail": "brief",
        },
        "tools": {
            "detail": "brief",
            "include": ["*"],
            "exclude": [],
            "max_tools": 40,
            "dedupe": True,
            "sources": [],
        },
        "agents": {
            "inherit": True,
            "merge": "nearest-wins",
            "include_body": True,
            "max_depth": 6,
        },
        "templates": {
            "root": "templates",
            "entry": "agent-context.md",
            "strict": False,
            "variables": {},
        },
        "capabilities": {
            "enabled": True,
            "unknown_policy": "warn",    # error | warn | ignore
        },
        "output": {
            "dir": "dist",
            "files": {"context": "CONTEXT.md", "plan": "context-plan.json"},
            "include_header": True,
            "eol": "\n",
        },
        "cache": {
            "dir": "data/cache",
            "enabled": True,
            "ttl": 0,
        },
        "telemetry": {
            "events": [],
            "max_events": 500,
        },
        "rules": {},
    }


def validate(raw: Dict[str, Any], source: str = "config") -> Dict[str, Any]:
    """校验并归一，返回可用的配置 dict。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigSchemaError("配置文件根节点必须是 object", source=source)

    unknown = sorted(set(raw) - TOP_KEYS)
    if unknown:
        raise ConfigSchemaError(
            "未知配置项: %s（允许的顶层键: %s）"
            % (", ".join(unknown), ", ".join(sorted(TOP_KEYS))),
            source=source)

    cfg = M.deep_merge(load_defaults(), raw)

    _validate_workspace(cfg, source)
    _validate_budget(cfg, source)
    _validate_layers(cfg, source)
    _validate_skills(cfg, source)
    _validate_tools(cfg, source)
    _validate_agents(cfg, source)
    _validate_templates(cfg, source)
    _validate_output(cfg, source)

    return cfg


def _validate_workspace(cfg: Dict[str, Any], source: str) -> None:
    ws = M.expect_map(cfg.get("workspace"), "workspace", source)
    ws["root"] = M.expect_str(ws.get("root"), "workspace.root", ".", source)
    ws["cwd"] = M.expect_str(ws.get("cwd"), "workspace.cwd", ".", source)
    ws["ignore_dirs"] = [str(x) for x in
                         M.expect_list(ws.get("ignore_dirs"),
                                       "workspace.ignore_dirs", source)]
    ws["ignore_globs"] = [str(x) for x in
                          M.expect_list(ws.get("ignore_globs"),
                                        "workspace.ignore_globs", source)]
    ws["max_file_bytes"] = M.expect_int(ws.get("max_file_bytes"),
                                        "workspace.max_file_bytes",
                                        262144, source)
    if ws["max_file_bytes"] <= 0:
        raise ConfigSchemaError("workspace.max_file_bytes 必须为正", source=source)
    ws["respect_gitignore"] = M.expect_bool(
        ws.get("respect_gitignore"), "workspace.respect_gitignore", True, source)
    cfg["workspace"] = ws


def _validate_budget(cfg: Dict[str, Any], source: str) -> None:
    b = M.expect_map(cfg.get("budget"), "budget", source)
    b["total"] = M.expect_int(b.get("total"), "budget.total", 60000, source)
    if b["total"] < 500:
        raise ConfigSchemaError(
            "budget.total=%d 太小（<500），连系统提示都放不下" % b["total"],
            source=source)

    reserve = M.expect_map(b.get("reserve"), "budget.reserve", source)
    for k in ("system", "tools", "output"):
        reserve[k] = M.expect_int(reserve.get(k), "budget.reserve.%s" % k,
                                  0, source)
        if reserve[k] < 0:
            raise ConfigSchemaError("budget.reserve.%s 不能为负" % k,
                                    source=source)
    b["reserve"] = reserve

    b["hard_cap_ratio"] = float(b.get("hard_cap_ratio") or 0.98)
    if not 0.5 <= b["hard_cap_ratio"] <= 1.0:
        raise ConfigSchemaError(
            "budget.hard_cap_ratio 应在 [0.5, 1.0]，实际 %s" % b["hard_cap_ratio"],
            source=source)

    b["strategy"] = M.one_of(b.get("strategy"), "budget.strategy",
                             ["fail", "shrink-flex", "shrink-all"],
                             "shrink-flex", source)
    b["min_shrink_lines"] = M.expect_int(b.get("min_shrink_lines"),
                                         "budget.min_shrink_lines", 3, source)
    cfg["budget"] = b


def _validate_layers(cfg: Dict[str, Any], source: str) -> None:
    layers = [str(x) for x in M.expect_list(cfg.get("layers"), "layers", source)]
    if not layers:
        layers = ["agents", "skills", "tools", "files"]
    allowed = {"agents", "skills", "tools", "files"}
    bad = [l for l in layers if l not in allowed]
    if bad:
        raise ConfigSchemaError(
            "layers 含未知层: %s（可选 %s）"
            % (", ".join(bad), ", ".join(sorted(allowed))), source=source)
    if len(set(layers)) != len(layers):
        raise ConfigSchemaError("layers 有重复项", source=source)
    cfg["layers"] = layers


def _validate_skills(cfg: Dict[str, Any], source: str) -> None:
    s = M.expect_map(cfg.get("skills"), "skills", source)
    s["mode"] = M.one_of(s.get("mode"), "skills.mode",
                         ["index", "full", "none"], "index", source)
    s["max_index_entries"] = M.expect_int(
        s.get("max_index_entries"), "skills.max_index_entries", 80, source)
    if s["max_index_entries"] < 1:
        raise ConfigSchemaError("skills.max_index_entries 至少为 1", source=source)
    s["auto_include"] = [str(x) for x in
                         M.expect_list(s.get("auto_include"),
                                       "skills.auto_include", source)]
    s["dependency_depth"] = M.expect_int(
        s.get("dependency_depth"), "skills.dependency_depth", 2, source)
    if not 0 <= s["dependency_depth"] <= 6:
        raise ConfigSchemaError(
            "skills.dependency_depth 应在 [0, 6]", source=source)
    s["trigger_match"] = M.one_of(s.get("trigger_match"),
                                  "skills.trigger_match",
                                  ["keyword", "exact", "fuzzy"], "keyword",
                                  source)
    s["index_detail"] = M.one_of(s.get("index_detail"),
                                 "skills.index_detail",
                                 ["full", "brief"], "brief", source)
    cfg["skills"] = s


def _validate_tools(cfg: Dict[str, Any], source: str) -> None:
    t = M.expect_map(cfg.get("tools"), "tools", source)
    t["detail"] = M.one_of(t.get("detail"), "tools.detail",
                          ["full", "brief", "name_only"], "brief", source)
    t["include"] = [str(x) for x in
                    M.expect_list(t.get("include"), "tools.include", source)]
    t["exclude"] = [str(x) for x in
                    M.expect_list(t.get("exclude"), "tools.exclude", source)]
    t["max_tools"] = M.expect_int(t.get("max_tools"), "tools.max_tools",
                                  40, source)
    if t["max_tools"] < 1:
        raise ConfigSchemaError("tools.max_tools 至少为 1", source=source)
    t["dedupe"] = M.expect_bool(t.get("dedupe"), "tools.dedupe", True, source)
    sources = M.expect_list(t.get("sources"), "tools.sources", source)
    clean: List[Dict[str, Any]] = []
    for i, item in enumerate(sources):
        if isinstance(item, str):
            clean.append({"path": item, "server": "", "detail": t["detail"]})
            continue
        if not isinstance(item, dict):
            raise ConfigSchemaError("tools.sources[%d] 应为 string 或 object" % i,
                                    source=source)
        path = M.expect_str(item.get("path"), "tools.sources[%d].path" % i,
                            "", source)
        if not path:
            raise ConfigSchemaError("tools.sources[%d] 缺少 path" % i,
                                    source=source)
        clean.append({
            "path": path,
            "server": M.expect_str(item.get("server"),
                                   "tools.sources[%d].server" % i, "", source),
            "detail": M.one_of(item.get("detail"),
                               "tools.sources[%d].detail" % i,
                               ["full", "brief", "name_only"], t["detail"],
                               source),
        })
    t["sources"] = clean
    cfg["tools"] = t


def _validate_agents(cfg: Dict[str, Any], source: str) -> None:
    a = M.expect_map(cfg.get("agents"), "agents", source)
    a["inherit"] = M.expect_bool(a.get("inherit"), "agents.inherit", True, source)
    a["merge"] = M.one_of(a.get("merge"), "agents.merge",
                          ["nearest-wins", "append-only", "first-wins"],
                          "nearest-wins", source)
    a["include_body"] = M.expect_bool(a.get("include_body"),
                                      "agents.include_body", True, source)
    a["max_depth"] = M.expect_int(a.get("max_depth"), "agents.max_depth",
                                  6, source)
    cfg["agents"] = a


def _validate_templates(cfg: Dict[str, Any], source: str) -> None:
    t = M.expect_map(cfg.get("templates"), "templates", source)
    t["root"] = M.expect_str(t.get("root"), "templates.root",
                             "templates", source)
    t["entry"] = M.expect_str(t.get("entry"), "templates.entry",
                              "agent-context.md", source)
    t["strict"] = M.expect_bool(t.get("strict"), "templates.strict",
                                False, source)
    t["variables"] = M.expect_map(t.get("variables"),
                                  "templates.variables", source)
    cfg["templates"] = t


def _validate_output(cfg: Dict[str, Any], source: str) -> None:
    o = M.expect_map(cfg.get("output"), "output", source)
    o["dir"] = M.expect_str(o.get("dir"), "output.dir", "dist", source)
    files = M.expect_map(o.get("files"), "output.files", source)
    files["context"] = M.expect_str(files.get("context"),
                                    "output.files.context",
                                    "CONTEXT.md", source)
    files["plan"] = M.expect_str(files.get("plan"), "output.files.plan",
                                 "context-plan.json", source)
    o["files"] = files
    o["include_header"] = M.expect_bool(o.get("include_header"),
                                        "output.include_header", True, source)
    o["eol"] = "\r\n" if str(o.get("eol") or "\n") == "\r\n" else "\n"
    cfg["output"] = o


def check_capability_refs(cfg: Dict[str, Any],
                          cfg_path: str,
                          declarations: Dict[str, Any]) -> List[str]:
    """配置里声明的 capabilities 是否都真的被定义了。

    这是最大的一类「静默降级」来源：
    配置写了 `requires_capabilities: [sql_exec]`，
    但没有 skill 真正提供它，于是那一步永远被跳过，输出看着完整其实缺一段。
    """
    problems: List[str] = []
    declared = cfg.get("capabilities") or {}
    provided = set(declarations.get("provided") or [])

    for layer, items in (("skills", cfg.get("skills") or {}),):
        for key in ("requires",):
            for cap in M.expect_list(items.get(key), "%s.%s" % (layer, key),
                                     cfg_path):
                if str(cap) not in provided:
                    problems.append(
                        "配置 %s.%s 引用了未定义的能力 %r（提供方: %s）"
                        % (layer, key, cap, sorted(provided) or "无"))

    policy = (declared.get("unknown_policy") or "warn")
    if problems and policy == "error":
        raise ConfigRefError("; ".join(problems), source=cfg_path)
    return problems if policy != "ignore" else []


def resolve_profile(cfg: Dict[str, Any], name: str,
                    source: str = "") -> Dict[str, Any]:
    """应用 profiles.<name> 覆盖。"""
    profiles = M.expect_map(cfg.get("profiles"), "profiles", source)
    if name not in profiles:
        raise ConfigRefError(
            "profile %r 不存在（可用: %s）"
            % (name, ", ".join(sorted(profiles)) or "无"), source=source)
    patch = M.expect_map(profiles[name], "profiles.%s" % name, source)
    return M.deep_merge(cfg, patch)


def describe(cfg: Dict[str, Any]) -> List[str]:
    """人读的一行行摘要，给 `ctxport config --show` 用。"""
    b = cfg["budget"]
    reserve = b["reserve"]
    usable = b["total"] - reserve["system"] - reserve["tools"] - reserve["output"]
    return [
        "workspace.root      %s" % cfg["workspace"]["root"],
        "budget.total        %d tokens" % b["total"],
        "  预留 system       %d" % reserve["system"],
        "  预留 tools        %d" % reserve["tools"],
        "  预留 output       %d" % reserve["output"],
        "  可用于上下文       %d" % usable,
        "预算策略            %s" % b["strategy"],
        "装载层顺序          %s" % " -> ".join(cfg["layers"]),
        "skills.mode         %s" % cfg["skills"]["mode"],
        "tools.detail        %s (最多 %d 个)" % (cfg["tools"]["detail"],
                                                cfg["tools"]["max_tools"]),
        "templates.entry     %s/%s" % (cfg["templates"]["root"],
                                       cfg["templates"]["entry"]),
    ]


def validate_tool_schema_fragment(schema: Any, where: str) -> List[str]:
    """配置里内联 tool schema 时的轻量校验。"""
    return jsl.lint(schema, where)
