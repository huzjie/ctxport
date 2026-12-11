# -*- coding: utf-8 -*-
"""上下文包（context pack）子系统。

把「一个技能要用到的全部上下文」打包成一个内容寻址的字节块，
只在技能被真正选中时才装载。这是「两阶段加载」从索引走向正文的关键一步。

分层：
    model       —— 纯数据结构与不变量
    splitter    —— 把一个技能拆成 pack / fragment 两级
    integrity   —— 内容寻址、指纹、损坏检测
    store       —— 本地内容寻址存储（CAS）
    manifest    —— 包清单的读写与校验
    resolver    —— 名字解析（pack id / 别名 / 依赖位）
    linker      —— 跨包引用消解
    gc          —— 可达性分析 + 回收计划
    metrics     —— 装载收益度量
"""

from __future__ import annotations

__all__ = [
    "model",
    "splitter",
    "integrity",
    "store",
    "manifest",
    "resolver",
    "linker",
    "gc",
    "metrics",
]
