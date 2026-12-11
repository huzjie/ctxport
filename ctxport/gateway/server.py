"""HTTP 网关（零依赖，标准库 http.server）。

生产部署放在 nginx / 反代后面；这里不实现 TLS、不实现鉴权以外的任何花活。
鉴权只有一种：`Authorization: Bearer <token>`，token 从环境变量读，
常量时间比较（避免时序侧信道）。

为什么用 ThreadingHTTPServer 而不是自己写 socket 循环：
标准库已经处理了 keep-alive、chunked、error page 这些脏活；
并发模型是「一个请求一个线程」，对编译服务这种 CPU 轻、IO 中等的场景足够。
"""

from __future__ import annotations

import hmac
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from ctxport.compile import compiler
from ctxport.config import loader as cfg_loader
from ctxport.errors import CtxportError
from ctxport.gateway import cache as cache_mod
from ctxport.util import jsonx

DEFAULT_MAX_BODY = 256 * 1024
DEFAULT_QUERY_LEN = 2000


class GatewayState:
    """共享状态：配置 + 缓存 + 计数器。"""

    def __init__(self, root: str, cfg: Dict[str, Any],
                 capacity: int = 64, ttl: float = 300.0) -> None:
        self.root = root
        self.cfg = cfg
        self.cache = cache_mod.CompileCache(capacity=capacity, ttl=ttl)
        self.lock = threading.Lock()
        self.counters = {"requests": 0, "errors": 0, "compiles": 0,
                         "cache_hit": 0, "cache_miss": 0}
        self.started = time.monotonic()
        self.token = os.environ.get("CTXPORT_TOKEN", "")

    def bump(self, name: str, n: int = 1) -> None:
        with self.lock:
            self.counters[name] = self.counters.get(name, 0) + n

    def fingerprint(self) -> str:
        ttl = float((self.cfg.get("cache") or {}).get("ttl") or 30)
        key = "_fp"
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        fp = cache_mod.workspace_fingerprint(self.root)
        self.cache.put(key, fp, "", 0)
        return fp

    def compile(self, query: str, profile: str = "",
                budget: Optional[int] = None,
                files: Optional[list] = None) -> compiler.Compilation:
        overrides: Dict[str, Any] = {"budget": {"total": budget}} if budget else None
        lc = cfg_loader.load(self.root, None, profile or None, overrides)
        fp = self.fingerprint()
        key = self.cache.make_key("ws", self.root, profile, query,
                                  budget, tuple(files or ()))

        def factory() -> compiler.Compilation:
            self.bump("compiles")
            return compiler.compile_workspace(self.root, lc.data,
                                              query=query, profile=profile,
                                              files=files)

        t0 = time.monotonic()
        hit_before = self.cache.stats["hit"]
        comp = self.cache.get_or_compute(key, fp, factory)
        if self.cache.stats["hit"] > hit_before:
            self.bump("cache_hit")
        else:
            self.bump("cache_miss")
        return comp


def make_handler(state: GatewayState) -> type:
    class Handler(BaseHTTPRequestHandler):
        server_version = "ctxport/1.0"
        protocol_version = "HTTP/1.1"

        # -- 路由 ---------------------------------------------------------
        def do_GET(self) -> None:                      # noqa: N802
            self._dispatch("GET")

        def do_POST(self) -> None:                     # noqa: N802
            self._dispatch("POST")

        def log_message(self, fmt: str, *args: Any) -> None:
            # 默认实现会往 stderr 打，容器里会污染日志采集；走自己的格式
            if os.environ.get("CTXPORT_ACCESS_LOG"):
                print("[access] %s %s" % (self.command, self.path))

        # -- 公共 ---------------------------------------------------------
        def _dispatch(self, method: str) -> None:
            state.bump("requests")
            parsed = urlparse(self.path)
            route = parsed.path.rstrip("/") or "/"
            qs = parse_qs(parsed.query)

            if route == "/healthz":
                return self._json(200, self._health())

            if state.token and not self._auth_ok():
                return self._json(401, {"error": "unauthorized"})

            try:
                if method == "GET" and route == "/v1/context":
                    return self._context(qs)
                if method == "POST" and route == "/v1/compile":
                    return self._compile_post()
                if method == "GET" and route == "/v1/skills":
                    return self._skills(qs)
                if method == "GET" and route == "/v1/plan":
                    return self._plan(qs)
                if method == "GET" and route == "/v1/stats":
                    return self._json(200, state.cache.snapshot())
                if route == "/":
                    return self._json(200, {"service": "ctxport",
                                            "docs": "/healthz /v1/context"})
            except CtxportError as exc:
                state.bump("errors")
                return self._json(getattr(exc, "exit_code", 1) and 400,
                                  {"error": exc.code, "message": exc.message,
                                   "context": exc.context})
            except Exception as exc:                   # noqa: BLE001
                state.bump("errors")
                return self._json(500, {"error": "internal",
                                        "message": str(exc)})

            return self._json(404, {"error": "not_found", "path": route})

        def _auth_ok(self) -> bool:
            header = self.headers.get("Authorization", "")
            if not header.startswith("Bearer "):
                return False
            given = header[7:].strip()
            return hmac.compare_digest(given, state.token)

        def _health(self) -> Dict[str, Any]:
            return {
                "ok": True,
                "uptime_s": round(time.monotonic() - state.started, 1),
                "compiles": state.counters["compiles"],
                "cache": {"size": state.cache.snapshot()["size"],
                          "hit": state.cache.stats["hit"],
                          "miss": state.cache.stats["miss"]},
            }

        def _context(self, qs: Dict[str, list]) -> None:
            query = (qs.get("query") or [""])[0][:DEFAULT_QUERY_LEN]
            profile = (qs.get("profile") or [""])[0]
            budget = _as_int((qs.get("budget") or [None])[0])
            fmt = (qs.get("format") or ["text"])[0]
            comp = state.compile(query, profile, budget)
            if not comp.ok:
                return self._json(422, {"error": "compile_failed",
                                        "warnings": comp.warnings})
            if fmt == "json":
                return self._json(200, {
                    "context": comp.context,
                    "tokens": comp.costs.get("final", 0),
                    "budget": comp.allocation.to_dict() if comp.allocation else {},
                    "skills": comp.selection.order if comp.selection else [],
                })
            return self._text(200, comp.context)

        def _plan(self, qs: Dict[str, list]) -> None:
            query = (qs.get("query") or [""])[0][:DEFAULT_QUERY_LEN]
            comp = state.compile(query)
            return self._json(200, comp.plan)

        def _skills(self, qs: Dict[str, list]) -> None:
            comp = state.compile((qs.get("query") or [""])[0])
            ws = comp.workspace
            return self._json(200, {
                "total": len(ws.skills) if ws else 0,
                "selected": comp.selection.order if comp.selection else [],
                "index": [{"id": s.id, "description": s.description,
                           "triggers": s.triggers, "path": s.rel_path}
                          for s in (ws.skills if ws else [])],
            })

        def _compile_post(self) -> None:
            length = _as_int(self.headers.get("Content-Length")) or 0
            if length > DEFAULT_MAX_BODY:
                return self._json(413, {"error": "body_too_large"})
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                return self._json(400, {"error": "bad_json"})
            if not isinstance(payload, dict):
                return self._json(400, {"error": "bad_json",
                                        "message": "body 必须是 object"})

            comp = state.compile(
                str(payload.get("query") or "")[:DEFAULT_QUERY_LEN],
                str(payload.get("profile") or ""),
                _as_int(payload.get("budget")),
                payload.get("files") if isinstance(payload.get("files"), list)
                else None)
            body = {
                "context": comp.context,
                "plan": comp.plan,
                "ok": comp.ok,
                "warnings": comp.warnings,
            }
            return self._json(200 if comp.ok else 422, body)

        # -- 输出 ---------------------------------------------------------
        def _json(self, status: int, payload: Any) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _text(self, status: int, payload: str) -> None:
            data = payload.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def _as_int(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def serve(root: str, host: str = "127.0.0.1", port: int = 8787,
          capacity: int = 64, ttl: float = 300.0,
          profile: str = "") -> None:
    lc = cfg_loader.load(root, None, profile or None)
    state = GatewayState(root, lc.data, capacity, ttl)
    handler = make_handler(state)
    httpd = ThreadingHTTPServer((host, port), handler)
    httpd.daemon_threads = True
    print("ctxport gateway listening on http://%s:%d" % (host, port))
    if state.token:
        print("bearer token: 已启用（CTXPORT_TOKEN）")
    try:
        httpd.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\nshutdown")
    finally:
        httpd.server_close()


def create_app(root: str = ".", capacity: int = 64,
               ttl: float = 300.0) -> Tuple[Any, GatewayState]:
    """给测试用的工厂：返回 (server, state)，调用方负责 shutdown。"""
    lc = cfg_loader.load(root)
    state = GatewayState(root, lc.data, capacity, ttl)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    server.daemon_threads = True
    return server, state
