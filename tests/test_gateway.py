"""网关与遥测测试：缓存单飞、指纹失效、HTTP 端点、指标格式。"""

from __future__ import annotations

import json
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

from ctxport.gateway import cache as cache_mod
from ctxport.telemetry import events

from tests.helpers import TempWorkspace, minimal_config


class TestCache(unittest.TestCase):
    def test_put_get(self):
        c = cache_mod.CompileCache(capacity=4, ttl=60)
        c.put("k", {"v": 1}, "fp")
        self.assertEqual(c.get("k"), {"v": 1})

    def test_miss(self):
        c = cache_mod.CompileCache()
        self.assertIsNone(c.get("nope"))

    def test_fingerprint_mismatch_invalidates(self):
        c = cache_mod.CompileCache()
        c.put("k", 1, "old")
        self.assertIsNone(c.get("k", "new"))

    def test_ttl_expiry(self):
        c = cache_mod.CompileCache(ttl=1)
        c.put("k", 1, "fp")
        c._data["k"].created -= 5          # 手动把创建时间推到过去
        self.assertIsNone(c.get("k", "fp"))
        self.assertGreaterEqual(c.stats["expired"], 1)

    def test_eviction(self):
        c = cache_mod.CompileCache(capacity=2, pin=0)
        c.put("a", 1, "fp")
        c.put("b", 2, "fp")
        c.put("c", 3, "fp")
        self.assertLessEqual(c.snapshot()["size"], 2)

    def test_get_or_compute_called_once(self):
        c = cache_mod.CompileCache()
        calls = []

        def factory():
            calls.append(1)
            return "v"

        for _ in range(3):
            self.assertEqual(c.get_or_compute("k", "fp", factory), "v")
        self.assertEqual(len(calls), 1)

    def test_single_flight_coalescing(self):
        c = cache_mod.CompileCache()
        calls = []
        barrier = threading.Barrier(6)

        def factory():
            calls.append(1)
            time.sleep(0.15)
            return "v"

        def worker():
            barrier.wait()
            c.get_or_compute("same", "fp", factory)

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        # 允许 1 次主导 + 少量在 put 前完成的重复，但绝不该是 6 次
        self.assertLessEqual(len(calls), 2)

    def test_invalidate(self):
        c = cache_mod.CompileCache()
        c.put("k", 1, "fp")
        self.assertEqual(c.invalidate("k"), 1)
        self.assertIsNone(c.get("k"))

    def test_sweep(self):
        c = cache_mod.CompileCache(ttl=1)
        c.put("k", 1, "fp")
        c._data["k"].created -= 10
        self.assertEqual(c.sweep(), 1)

    def test_workspace_fingerprint_stable(self):
        with TempWorkspace() as ws:
            ws.skill("a")
            f1 = cache_mod.workspace_fingerprint(ws.root)
            f2 = cache_mod.workspace_fingerprint(ws.root)
            self.assertEqual(f1, f2)

    def test_workspace_fingerprint_changes(self):
        with TempWorkspace() as ws:
            ws.skill("a", desc="原描述")
            f1 = cache_mod.workspace_fingerprint(ws.root)
            ws.skill("a", desc="新描述")
            f2 = cache_mod.workspace_fingerprint(ws.root)
            self.assertNotEqual(f1, f2)


class TestGatewayHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from ctxport.gateway import server
        cls.ws = TempWorkspace()
        cls.ws.agents("AGENTS.md", rules="style: spaces\n")
        cls.ws.skill("deploy", triggers="部署", desc="部署服务")
        cls.ws.tools("specs/mcp.json")
        cls.ws.config(minimal_config())
        cls.httpd, cls.state = server.create_app(cls.ws.root)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever,
                                      kwargs={"poll_interval": 0.05})
        cls.thread.daemon = True
        cls.thread.start()
        time.sleep(0.15)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.ws.cleanup()

    def _get(self, path):
        # URL 必须是纯 ASCII：中文查询串要先 percent-encode，
        # 否则 http.client 在 putrequest 阶段就会抛 UnicodeEncodeError。
        url = "http://127.0.0.1:%d%s" % (
            self.port, urllib.parse.quote(path, safe="/?=&"))

        try:
            with urllib.request.urlopen(url, timeout=10) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def test_healthz(self):
        code, body = self._get("/healthz")
        self.assertEqual(code, 200)
        self.assertIn("ok", json.loads(body))

    def test_context_text(self):
        code, body = self._get("/v1/context?query=部署")
        self.assertEqual(code, 200)
        self.assertIn("技能索引", body)

    def test_context_json(self):
        code, body = self._get("/v1/context?query=部署&format=json")
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertIn("deploy", payload["skills"])

    def test_plan(self):
        code, body = self._get("/v1/plan?query=部署")
        self.assertEqual(code, 200)
        self.assertIn("schema_version", json.loads(body))

    def test_skills(self):
        code, body = self._get("/v1/skills")
        self.assertEqual(code, 200)
        self.assertGreaterEqual(json.loads(body)["total"], 1)

    def test_stats(self):
        code, body = self._get("/v1/stats")
        self.assertEqual(code, 200)
        self.assertIn("stats", json.loads(body))

    def test_404(self):
        code, _ = self._get("/v1/nope")
        self.assertEqual(code, 404)

    def test_root(self):
        code, body = self._get("/")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["service"], "ctxport")

    def test_post_compile(self):
        url = "http://127.0.0.1:%d/v1/compile" % self.port
        payload = json.dumps({"query": "部署"}).encode("utf-8")
        req = urllib.request.Request(url, data=payload, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        self.assertTrue(body["ok"])
        self.assertIn("context", body)

    def test_post_bad_json(self):
        url = "http://127.0.0.1:%d/v1/compile" % self.port
        req = urllib.request.Request(url, data=b"{not json", method="POST")
        try:
            urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 400)
        else:
            self.fail("应当返回 400")


class TestTelemetry(unittest.TestCase):
    def test_recorder_counts(self):
        rec = events.Recorder(capacity=10)
        rec.emit("a", x=1)
        rec.emit("a", x=2)
        self.assertEqual(rec.counts["a"], 2)

    def test_disabled(self):
        rec = events.Recorder(enabled=False)
        self.assertIsNone(rec.emit("a"))

    def test_event_line_is_json(self):
        ev = events.Event("kind", {"k": "值"})
        self.assertEqual(json.loads(ev.to_line())["k"], "值")

    def test_ring_buffer_bound(self):
        rec = events.Recorder(capacity=3)
        for i in range(10):
            rec.emit("x", i=i)
        self.assertEqual(len(rec.events), 3)

    def test_plan_event(self):
        ev = events.plan_event({"budget": {"used": 10, "available": 20,
                                          "actions": [{}]},
                                "stats": {"skills_selected": 2},
                                "warnings": [], "query": "q"})
        self.assertEqual(ev.kind, "plan.compile")
        self.assertEqual(ev.data["budget_used"], 10)

    def test_gate_event(self):
        ev = events.gate_event({"ok": False, "blocked": ["a"], "degraded": []})
        self.assertEqual(ev.data["blocked"], 1)

    def test_metrics_prometheus(self):
        m = events.Metrics()
        m.observe_plan({"budget": {"used": 100, "headroom": 20, "actions": []},
                        "stats": {"skills_selected": 3, "tools_found": 5},
                        "gate": {"ok": True}, "warnings": [],
                        "context_fingerprint": "abc"})
        text = m.render("prometheus")
        self.assertIn("ctxport_compile_total 1", text)
        self.assertIn('fp="abc"', text)

    def test_metrics_json(self):
        m = events.Metrics()
        m.inc("x")
        payload = json.loads(m.render("json"))
        self.assertEqual(payload["counters"]["x"], 1)

    def test_span_tree(self):
        root = events.Span("r")
        child = root.child("c")
        child.attrs["k"] = 1
        child.end()
        root.end()
        lines = root.render()
        self.assertTrue(lines[0].startswith("r"))
        self.assertEqual(root.to_dict()["children"][0]["name"], "c")

    def test_trace_plan(self):
        span = events.trace_plan({"items": [{"key": "a", "kind": "skills",
                                             "level": "full", "cost": 3}],
                                  "budget": {"used": 3, "available": 10,
                                             "actions": []}})
        self.assertTrue(span.render())


if __name__ == "__main__":
    unittest.main()
