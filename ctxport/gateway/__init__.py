"""网关层：把编译好的上下文以 HTTP 服务方式提供。

为什么需要服务形态：
  真实用法是「多个 agent 租户、多份仓库」。每次请求都扫全盘不现实，
  所以进程内维护一个带 TTL 的编译缓存，按 (workspace, profile, query)
  做键；仓库指纹变化时才重编译。

服务端只做三件事：
    GET  /healthz            存活
    GET  /v1/context         ?query=&profile=&budget=
    POST /v1/compile         指定路径/文件，返回 plan
    GET  /v1/skills          技能清单
不提供写操作——上下文装载器改动仓库就是灾难。
"""

from __future__ import annotations
