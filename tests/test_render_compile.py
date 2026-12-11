"""渲染层与编译层测试：索引渲染、工具裁剪、范围请求、端到端编译。"""

from __future__ import annotations

import json
import os
import unittest

from ctxport.compile import compiler
from ctxport.config import schema as cfg_schema
from ctxport.discovery import workspace as ws_mod
from ctxport.render import files as files_render
from ctxport.render import range as range_render
from ctxport.render import skills as skills_render
from ctxport.render import template_render
from ctxport.render import tools as tools_render

from tests.helpers import TempWorkspace, minimal_config


class TestSkillRender(unittest.TestCase):
    def setUp(self):
        from ctxport.parser import skillmd
        self.items = [skillmd.parse(
            "---\nname: a\ndescription: 甲技能\ntriggers: [部署]\npriority: 10\n---\n正文\n",
            "skills/a/SKILL.md"),
            skillmd.parse(
            "---\nname: b\ndescription: " + "长" * 400 + "\n---\n正文\n",
            "skills/b/SKILL.md")]

    def test_index_contains_id_and_desc(self):
        out = skills_render.render_index(self.items)
        self.assertIn("`a`", out)
        self.assertIn("甲技能", out)

    def test_brief_truncates_long_desc(self):
        out = skills_render.render_index(self.items, "brief")
        self.assertIn("…", out)

    def test_full_keeps_triggers(self):
        out = skills_render.render_index(self.items, "full")
        self.assertIn("触发", out)

    def test_empty(self):
        self.assertIn("没有", skills_render.render_index([]))

    def test_stats(self):
        got = skills_render.stats(self.items)
        self.assertEqual(got["count"], 2)
        self.assertEqual(got["with_triggers"], 1)

    def test_bodies(self):
        self.assertIn("正文", skills_render.render_bodies(self.items))


class TestToolRender(unittest.TestCase):
    def setUp(self):
        from ctxport.parser import mcpspec
        self.tools = [
            mcpspec.from_dict({"name": "read_file", "server": "fs",
                               "description": "读文件。第二句多余。",
                               "parameters": {"type": "object", "properties": {
                                   "path": {"type": "string"}},
                                   "required": ["path"]}})]

    def test_required_marked(self):
        out = tools_render.render_tools(self.tools, "brief")
        self.assertIn("*path", out)

    def test_optional_marked(self):
        from ctxport.parser import mcpspec
        t = mcpspec.from_dict({"name": "x", "description": "d",
                               "parameters": {"properties": {
                                   "a": {"type": "string"}}}})
        out = tools_render.render_tools([t], "brief")
        self.assertIn("a?", out)

    def test_name_only(self):
        out = tools_render.render_tools(self.tools, "name_only")
        # name_only 档位不列参数行，但保留表头说明
        self.assertNotIn("   参数:", out)

    def test_empty(self):
        self.assertIn("没有", tools_render.render_tools([]))

    def test_rules_render(self):
        from ctxport.parser import agentsmd
        doc = agentsmd.parse("---\nstyle: tabs\n---\n\n正文\n", "AGENTS.md")
        out = tools_render.render_rules([doc])
        self.assertIn("style", out)
        self.assertIn("正文", out)

    def test_chain_summary_without_body(self):
        from ctxport.parser import agentsmd
        doc = agentsmd.parse("---\nstyle: tabs\n---\n\n正文\n", "AGENTS.md")
        out = tools_render.render_chain_summary([doc])
        self.assertIn("style", out)
        self.assertNotIn("正文", out)


class TestRange(unittest.TestCase):
    def test_full(self):
        spec = range_render.parse("a.py")
        self.assertTrue(spec.is_full)

    def test_window(self):
        spec = range_render.parse("a.py:10-40")
        self.assertEqual((spec.start, spec.end), (10, 40))

    def test_open_end(self):
        spec = range_render.parse("a.py:10-")
        self.assertEqual((spec.start, spec.end), (10, None))

    def test_alias(self):
        spec = range_render.parse("a.py:10-40@db")
        self.assertEqual(spec.display(), "db")

    def test_invalid_order(self):
        with self.assertRaises(Exception):
            range_render.parse("a.py:40-10")

    def test_zero_line(self):
        with self.assertRaises(Exception):
            range_render.parse("a.py:0-5")

    def test_slice(self):
        text = "".join("line%d\n" % i for i in range(1, 11))   # 10 行
        body, meta = range_render.slice_lines(text, 3, 5)
        self.assertEqual(body, "line3\nline4\nline5\n")
        # 10 行里取了 3 行，省略 7 行
        self.assertEqual(meta["omitted"], 7)

    def test_slice_beyond(self):
        body, meta = range_render.slice_lines("a\nb\n", 10, 20)
        self.assertEqual(body, "")
        self.assertTrue(meta["truncated"])

    def test_header(self):
        spec = range_render.parse("a.py:1-3")
        _, meta = range_render.slice_lines("a\nb\nc\nd\n", 1, 3)
        self.assertIn("1-3", range_render.render_header(spec, meta))


class TestFilesRender(unittest.TestCase):
    def test_binary_detected(self):
        self.assertTrue(files_render.is_binary(b"\x89PNG\x00\x01"))

    def test_text_not_binary(self):
        self.assertFalse(files_render.is_binary("你好".encode("utf-8")))

    def test_load_and_truncate(self):
        with TempWorkspace() as ws:
            ws.write("a.txt", "x\n" * 500)
            got = files_render.load(ws.root, "a.txt", max_bytes=200)
            self.assertTrue(got["truncated"])
            self.assertLess(len(got["content"]), 400)

    def test_max_lines(self):
        with TempWorkspace() as ws:
            ws.write("a.txt", "l\n" * 100)
            got = files_render.load(ws.root, "a.txt", max_lines=10)
            self.assertTrue(got["truncated"])
            self.assertEqual(got["content"].count("\n"), 10)

    def test_escape_blocked(self):
        with TempWorkspace() as ws:
            with self.assertRaises(Exception):
                files_render.load(ws.root, "../../etc/passwd")

    def test_missing_file(self):
        with TempWorkspace() as ws:
            with self.assertRaises(Exception):
                files_render.load(ws.root, "nope.txt")

    def test_lang_map(self):
        with TempWorkspace() as ws:
            ws.write("a.py", "print(1)\n")
            self.assertEqual(files_render.load(ws.root, "a.py")["lang"], "python")


class TestTemplateRender(unittest.TestCase):
    def test_builtin_scaffold_used_without_template(self):
        with TempWorkspace() as ws:
            cfg = cfg_schema.validate({})
            out = template_render.render(ws.root, cfg,
                                         {"agents": "A", "skills": "S",
                                          "tools": "T", "files": "",
                                          "index": "IDX"},
                                         {})
            self.assertIn("IDX", out)
            self.assertIn("A", out)

    def test_template_used(self):
        with TempWorkspace() as ws:
            ws.write("templates/agent-context.md",
                     "HEAD\n{{layers.agents}}\nTAIL\n")
            cfg = cfg_schema.validate({})
            out = template_render.render(ws.root, cfg,
                                         {"agents": "AGENT"}, {})
            self.assertIn("HEAD", out)
            self.assertIn("AGENT", out)
            self.assertIn("TAIL", out)

    def test_check_detects_unknown_var(self):
        with TempWorkspace() as ws:
            ws.write("templates/agent-context.md", "{{bogus_var}}")
            cfg = cfg_schema.validate({})
            self.assertTrue(template_render.check(ws.root, cfg))

    def test_check_ok(self):
        with TempWorkspace() as ws:
            ws.write("templates/agent-context.md",
                     "{{layers.agents}}{{#degraded}}{{key}}{{/degraded}}")
            cfg = cfg_schema.validate({})
            self.assertEqual(template_render.check(ws.root, cfg), [])


class TestCompiler(unittest.TestCase):
    def _build(self, cfg_text=None, **skill_kw):
        ws = TempWorkspace()
        ws.agents("AGENTS.md", rules="style: spaces\n")
        ws.skill("deploy", triggers="部署", desc="部署服务", **skill_kw)
        ws.skill("test-run", triggers="测试", desc="跑测试")
        ws.tools("specs/mcp.json")
        ws.config(cfg_text or minimal_config())
        return ws

    def test_compile_end_to_end(self):
        with self._build() as ws:
            from ctxport.config import loader
            lc = loader.load(ws.root)
            comp = compiler.compile_workspace(ws.root, lc.data, query="帮我部署")
            self.assertTrue(comp.ok)
            self.assertIn("deploy", comp.selection.order)
            self.assertIn("技能索引", comp.context)

    def test_plan_is_json_serializable(self):
        with self._build() as ws:
            from ctxport.config import loader
            lc = loader.load(ws.root)
            comp = compiler.compile_workspace(ws.root, lc.data, query="部署")
            json.dumps(comp.plan, ensure_ascii=False)

    def test_gate_blocks_on_missing_capability(self):
        with self._build() as ws:
            # 先确认 needy 会因触发词被选中，否则门控根本没机会跑
            ws.skill("needy", triggers="迁移",
                     extra="requires_capabilities: [ghost]\n")
            data = cfg_schema.validate({})
            data["capabilities"]["unknown_policy"] = "error"
            comp = compiler.compile_workspace(ws.root, data, query="帮我迁移数据库")
            self.assertIn("needy", comp.selection.order)
            self.assertFalse(comp.ok)
            self.assertTrue(comp.gate.blocked)

    def test_excluded_skill(self):
        with self._build() as ws:
            from ctxport.config import loader
            lc = loader.load(ws.root)
            comp = compiler.compile_workspace(ws.root, lc.data,
                                              query="部署",
                                              excluded=["deploy"])
            self.assertNotIn("deploy", comp.selection.order)

    def test_files_layer(self):
        with self._build() as ws:
            ws.write("docs/spec.md", "# 规格\n内容\n")
            from ctxport.config import loader
            lc = loader.load(ws.root)
            comp = compiler.compile_workspace(ws.root, lc.data,
                                              files=["docs/spec.md"])
            self.assertIn("规格", comp.context)

    def test_semantic_diff(self):
        a = {"context_fingerprint": "aa", "budget": {"used": 10},
             "selection": {"order": ["x"]}, "layers": {"tools": []}}
        b = {"context_fingerprint": "bb", "budget": {"used": 20},
             "selection": {"order": ["y"]}, "layers": {"tools": []}}
        diffs = compiler.semantic_diff(a, b)
        self.assertTrue(any("移除的技能" in d for d in diffs))
        self.assertTrue(any("新增的技能" in d for d in diffs))

    def test_clean_workspace_still_compiles(self):
        with TempWorkspace() as ws:
            ws.config(minimal_config())
            data = cfg_schema.validate({})
            comp = compiler.compile_workspace(ws.root, data)
            self.assertTrue(comp.context)

    def test_no_skills_no_error(self):
        with self._build() as ws:
            from ctxport.config import loader
            lc = loader.load(ws.root)
            comp = compiler.compile_workspace(ws.root, lc.data, query="完全无关的请求")
            self.assertTrue(comp.ok)


if __name__ == "__main__":
    unittest.main()
