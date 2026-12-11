"""运维层测试：一致性检查、doctor 自检、合成工作区。"""

from __future__ import annotations

import os
import unittest

from ctxport.config import schema as cfg_schema
from ctxport.discovery import workspace as ws_mod
from ctxport.ops import bench, consistency, doctor

from tests.helpers import TempWorkspace, minimal_config


class TestConsistency(unittest.TestCase):
    def test_residual_placeholders(self):
        got = consistency.residual_placeholders("a {{x}} b {{y | default: 1}}")
        self.assertEqual(len(got), 2)

    def test_no_residual(self):
        self.assertEqual(consistency.residual_placeholders("正常文本"), [])

    def test_fence_balance(self):
        self.assertFalse(consistency.unbalanced_fences("```\na\n```\n"))
        self.assertTrue(consistency.unbalanced_fences("```\na\n"))

    def test_budget_sanity_overflow(self):
        self.assertTrue(consistency.budget_sanity(200, 100))

    def test_budget_sanity_tight(self):
        self.assertTrue(consistency.budget_sanity(99, 100))

    def test_budget_sanity_ok(self):
        self.assertEqual(consistency.budget_sanity(50, 100), [])

    def test_tool_required_mismatch(self):
        from ctxport.parser import mcpspec
        t = mcpspec.from_dict({"name": "f",
                               "parameters": {"properties": {"a": {}}}})
        fake = type("T", (), {"name": "f", "properties": {"a": {}},
                              "required": ["ghost"]})()
        self.assertTrue(consistency.tool_required_ok([fake]))

    def test_skill_paths_exist(self):
        with TempWorkspace() as ws:
            ws.skill("a")
            built = ws_mod.build(ws.root)
            self.assertEqual(consistency.skill_paths_exist(ws.root,
                                                           built.skills), [])

    def test_empty_scopes(self):
        got = consistency.check_paths_under_rules(".", ["src/**"], ["docs/a.md"])
        self.assertEqual(got["empty_scopes"], ["src/**"])


class TestDoctor(unittest.TestCase):
    def test_healthy_workspace(self):
        with TempWorkspace() as ws:
            ws.agents()
            ws.skill("a")
            ws.config(minimal_config())
            items = doctor.run(ws.root)
            fails = [i for i in items if i[0] == "FAIL"]
            self.assertEqual(fails, [])

    def test_missing_root(self):
        items = doctor.run("/nonexistent/path/here")
        self.assertTrue(any(i[0] == "FAIL" for i in items))

    def test_bad_config_detected(self):
        with TempWorkspace() as ws:
            ws.config("version: 1\nbudget:\n  total: 10\n")
            items = doctor.run(ws.root)
            self.assertTrue(any(i[0] == "FAIL" for i in items))

    def test_cycle_detected(self):
        with TempWorkspace() as ws:
            ws.write("a/SKILL.md", "---\nname: a\ndependencies: [b]\n---\n")
            ws.write("b/SKILL.md", "---\nname: b\ndependencies: [a]\n---\n")
            ws.config(minimal_config())
            items = doctor.run(ws.root)
            self.assertTrue(any("cycle" in i[1] or "依赖" in i[2]
                                for i in items if i[0] == "FAIL"))

    def test_doctor_render_json(self):
        with TempWorkspace() as ws:
            ws.config(minimal_config())
            items = doctor.run(ws.root)
            self.assertIn(doctor.render(items, as_json=True), (0, 4))


class TestBench(unittest.TestCase):
    def test_build_workspace(self):
        with TempWorkspace() as ws:
            stats = bench.build_workspace(ws.root, skills=12, agents=3,
                                         servers=1, tools_per_server=4)
            self.assertEqual(stats["skills"], 12)
            self.assertTrue(os.path.isfile(
                os.path.join(ws.root, "skills", "skill-000", "SKILL.md")))
            self.assertTrue(os.path.isfile(
                os.path.join(ws.root, "specs", "server0.json")))

    def test_deterministic_generation(self):
        with TempWorkspace() as a, TempWorkspace() as b:
            bench.build_workspace(a.root, skills=6, seed=7)
            bench.build_workspace(b.root, skills=6, seed=7)
            with open(os.path.join(a.root, "skills", "skill-001", "SKILL.md"),
                      encoding="utf-8") as f:
                ta = f.read()
            with open(os.path.join(b.root, "skills", "skill-001", "SKILL.md"),
                      encoding="utf-8") as f:
                tb = f.read()
            self.assertEqual(ta, tb)

    def test_bench_runs(self):
        with TempWorkspace() as ws:
            bench.build_workspace(ws.root, skills=10, agents=2,
                                 servers=1, tools_per_server=4)
            bench.write_workspace(ws.root) if False else None
            cfg = cfg_schema.validate({})
            data = bench.bench(ws.root, cfg, rounds=1)
            self.assertTrue(data["results"])
            self.assertIn("scan_ms", data["workspace"])

    def test_render_bench(self):
        data = {"workspace": {"root": ".", "scan_ms": 1.0, "skills": 1,
                              "agents": 1, "tools": 1},
                "rounds": 1,
                "results": [{"query": "q", "ms_min": 1, "ms_avg": 1,
                             "ms_max": 1, "tokens": 10, "skills": 1,
                             "degraded": 0, "ok": True}]}
        self.assertTrue(bench.render_bench(data))


class TestJsonschemaLite(unittest.TestCase):
    def test_lint_ok(self):
        from ctxport.util import jsonschema_lite as jsl
        self.assertEqual(jsl.lint({"type": "object", "properties": {
            "a": {"type": "string"}}, "required": ["a"]}), [])

    def test_lint_unknown_keyword(self):
        from ctxport.util import jsonschema_lite as jsl
        self.assertTrue(jsl.lint({"type": "object",
                                  "propeties": {"a": {}}}))

    def test_lint_required_not_defined(self):
        from ctxport.util import jsonschema_lite as jsl
        self.assertTrue(jsl.lint({"type": "object", "properties": {},
                                  "required": ["ghost"]}))

    def test_lint_bad_type(self):
        from ctxport.util import jsonschema_lite as jsl
        self.assertTrue(jsl.lint({"type": "objct"}))

    def test_validate_value(self):
        from ctxport.util import jsonschema_lite as jsl
        errs = jsl.validate({"a": 1}, {"type": "object", "properties": {
            "a": {"type": "string"}}})
        self.assertTrue(errs)

    def test_validate_ok(self):
        from ctxport.util import jsonschema_lite as jsl
        self.assertEqual(jsl.validate({"a": "x"}, {
            "type": "object", "properties": {"a": {"type": "string"}}}), [])

    def test_local_ref(self):
        from ctxport.util import jsonschema_lite as jsl
        schema = {"type": "object", "properties": {"a": {"$ref": "#/$defs/x"}},
                  "$defs": {"x": {"type": "string"}}}
        self.assertEqual(jsl.check_local_refs(schema), [])

    def test_missing_ref(self):
        from ctxport.util import jsonschema_lite as jsl
        schema = {"properties": {"a": {"$ref": "#/$defs/nope"}}}
        self.assertTrue(jsl.check_local_refs(schema))

    def test_external_ref_rejected(self):
        from ctxport.util import jsonschema_lite as jsl
        self.assertTrue(jsl.check_local_refs(
            {"properties": {"a": {"$ref": "other.json#/x"}}}))


if __name__ == "__main__":
    unittest.main()
