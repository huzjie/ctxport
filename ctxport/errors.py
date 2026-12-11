"""异常与错误码。

设计原则：**每类失败都必须是可分辨的**。
一路 `except Exception: pass` 会让「约束没生效」这种事故变成静默错误，
这正是上下文工程里最贵的一类事故。
"""

from __future__ import annotations


class CtxportError(Exception):
    """所有异常的共同基类，携带机器可读的错误码。"""

    code = "ctxport.error"
    exit_code = 1

    def __init__(self, message: str, **context: object) -> None:
        super().__init__(message)
        self.message = message
        self.context = dict(context)

    def __str__(self) -> str:
        if not self.context:
            return "[%s] %s" % (self.code, self.message)
        detail = " ".join("%s=%r" % (k, v) for k, v in sorted(self.context.items()))
        return "[%s] %s (%s)" % (self.code, self.message, detail)

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message,
                "context": self.context}


# --- 配置 ---------------------------------------------------------------

class ConfigError(CtxportError):
    code = "ctxport.config"


class ConfigNotFound(ConfigError):
    code = "ctxport.config.not_found"
    exit_code = 3


class ConfigSchemaError(ConfigError):
    code = "ctxport.config.schema"


class ConfigRefError(ConfigError):
    """跨引用的名字对不上——最容易写错、最应该早报的一类。"""
    code = "ctxport.config.ref"


# --- 解析 ---------------------------------------------------------------

class SourceError(CtxportError):
    code = "ctxport.source"


class FrontmatterError(SourceError):
    code = "ctxport.source.frontmatter"


class SpecParseError(SourceError):
    code = "ctxport.source.spec"


class TemplateError(SourceError):
    code = "ctxport.source.template"


# --- 依赖 / 图 ----------------------------------------------------------

class GraphError(CtxportError):
    code = "ctxport.graph"


class CycleDetected(GraphError):
    """技能或文件依赖成环。有限自动机无法表达不可数递归，只能报错。"""
    code = "ctxport.graph.cycle"

    def __init__(self, cycle: list) -> None:
        super().__init__("检测到依赖环: " + " -> ".join(cycle),
                         cycle=cycle)
        self.cycle = cycle


class MissingDependency(GraphError):
    code = "ctxport.graph.missing"


# --- 预算 ---------------------------------------------------------------

class BudgetError(CtxportError):
    code = "ctxport.budget"


class BudgetImpossible(BudgetError):
    """必需项加起来已经超预算——收缩算法救不了，只能改配置或加预算。"""
    code = "ctxport.budget.impossible"
    exit_code = 4


class BudgetOverflow(BudgetError):
    """可选/弹性项无论如何都塞不进，且策略禁止硬截断。"""
    code = "ctxport.budget.overflow"
    exit_code = 4


# --- 渲染 ---------------------------------------------------------------

class RenderError(CtxportError):
    code = "ctxport.render"


class MaxRoundsExceeded(RenderError):
    """模板渲染超过最大轮数——通常是变量互为引用（a: "{{b}}" b: "{{a}}"）。"""
    code = "ctxport.render.rounds"
    exit_code = 5
