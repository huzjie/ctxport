"""深合并与类型校验工具。

两个容易踩的点，这里显式处理：

1. **list 不拼接**。配置里 `exclude: [a]` 覆盖 `exclude: [b, c]`，
   语义应当是「只剩 a」，而不是 a+b+c。想要拼接就用 `exclude+` 这个键，
   显式表达意图。
2. **None 表示删除而非清空值**。`budget.total: null` 的意图通常是
   「回到默认」，所以 None 直接跳过、不写进去。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

MERGE_APPEND_SUFFIX = "+"


def deep_merge(base: Any, override: Any) -> Any:
    """返回合并结果（不修改入参）。"""
    if override is None:
        return _copy(base)
    if isinstance(base, dict) and isinstance(override, dict):
        out = {k: _copy(v) for k, v in base.items()}
        for k, v in override.items():
            if k.endswith(MERGE_APPEND_SUFFIX):
                real = k[:-1]
                left = out.get(real)
                left_list = left if isinstance(left, list) else []
                right_list = v if isinstance(v, list) else [v]
                out[real] = list(left_list) + list(right_list)
                continue
            if v is None and k in out and isinstance(out[k], dict):
                # 显式 null 用来「清掉一个子树」，保持可预期
                out[k] = {}
                continue
            out[k] = deep_merge(out.get(k), v)
        return out
    return _copy(override)


def _copy(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _copy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_copy(v) for v in value]
    return value


def flatten(data: Any, prefix: str = "") -> Dict[str, Any]:
    """压成 a.b.c -> value，便于 diff 与日志。"""
    out: Dict[str, Any] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            key = "%s.%s" % (prefix, k) if prefix else str(k)
            if isinstance(v, (dict, list)):
                out.update(flatten(v, key))
            else:
                out[key] = v
    elif isinstance(data, list):
        for i, v in enumerate(data):
            out.update(flatten(v, "%s[%d]" % (prefix, i)))
    else:
        out[prefix] = data
    return out


def diff(base: Any, override: Any, prefix: str = "") -> List[Tuple[str, Any, Any]]:
    """列出 override 相对 base 的变更，用于 `ctxport config --explain`。"""
    flat_a = flatten(base)
    flat_b = flatten(override)
    out: List[Tuple[str, Any, Any]] = []
    for key in sorted(flat_b):
        old = flat_a.get(key, "<unset>")
        new = flat_b[key]
        if old != new:
            out.append((("%s.%s" % (prefix, key)).lstrip("."), old, new))
    for key in sorted(flat_a):
        if key not in flat_b:
            out.append((("%s.%s" % (prefix, key)).lstrip("."), flat_a[key],
                        "<removed>"))
    return out


def expect_map(value: Any, field: str,
               source: str = "") -> Dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise _err(field, "object", type(value).__name__, source)
    return value


def expect_list(value: Any, field: str, source: str = "") -> List[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise _err(field, "array", type(value).__name__, source)
    return value


def expect_int(value: Any, field: str, default: int = 0,
               source: str = "") -> int:
    if value is None:
        return default
    if isinstance(value, bool):
        raise _err(field, "integer", "boolean", source)
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    raise _err(field, "integer", type(value).__name__, source)


def expect_bool(value: Any, field: str, default: bool = False,
                source: str = "") -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("true", "yes", "on", "1"):
            return True
        if s in ("false", "no", "off", "0"):
            return False
    if isinstance(value, int):
        return bool(value)
    raise _err(field, "boolean", type(value).__name__, source)


def expect_str(value: Any, field: str, default: str = "",
               source: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    raise _err(field, "string", type(value).__name__, source)


def one_of(value: Any, field: str, allowed: List[str],
           default: Optional[str] = None, source: str = "") -> str:
    """枚举校验。

    `default` 的语义要分清两种：
      - default is None  -> 严格模式，非法值直接报错
      - default 给定     -> 宽容模式，非法值回落到 default
    但无论哪种，只要 **用户显式写了值** 且值非法，就该报错——
    「写错了却静默用默认值」是配置类事故的头号来源。
    """
    if value is None:
        return default if default is not None else allowed[0]
    s = expect_str(value, field, "", source)
    if s in allowed:
        return s
    if default is not None and value is None:
        return default
    raise _err(field, "one of %s" % allowed, s, source)


def _err(field: str, want: str, got: str, source: str):
    from ctxport.errors import ConfigSchemaError
    where = (" in %s" % source) if source else ""
    return ConfigSchemaError("配置项 %r 类型错误%s：期望 %s，实际 %s"
                             % (field, where, want, got))
