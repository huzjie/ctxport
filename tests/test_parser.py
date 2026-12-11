"""解析层测试：front-matter、SKILL、AGENTS、MCP 工具定义。"""

from __future__ import annotations

import unittest

from ctxport.errors import ConfigSchemaError, FrontmatterError, SpecParseError
from ctxport.parser import agentsmd, frontmatter, mcpspec, skillmd


class TestFrontmatter(unittest.TestCase):
    def test_no_frontmatter(self):
        doc = frontmatter.split("# 标题\n正文")
        self.assertFalse(doc.had_frontmatter)
        self.assertEqual(doc.meta, {})
        self.assertEqual(doc.body, "# 标题\n正文")

    def test_basic(self):
        doc = frontmatter.split("---\nname: a\n---\nbody\n")
        self.assertTrue(doc.had_frontmatter)
        self.assertEqual(doc.meta["name"], "a")
        self.assertEqual(doc.body, "body\n")

    def test_bom_stripped(self):
        doc = frontmatter.split("\ufeff---\nname: a\n---\nx\n")
        self.assertTrue(doc.had_frontmatter)

    def test_crlf(self):
        doc = frontmatter.split("---\r\nname: a\r\n---\r\nx\r\n")
        self.assertEqual(doc.meta["name"], "a")

    def test_body_hr_not_confused(self):
        # 正文里的 --- 不能被当成 front-matter 结束符
        text = "---\nname: a\n---\npara\n\n---\n\nafter\n"
        doc = frontmatter.split(text)
        self.assertEqual(doc.meta["name"], "a")
        self.assertIn("after", doc.body)

    def test_unclosed_raises(self):
        with self.assertRaises(FrontmatterError):
            frontmatter.split("---\nname: a\nno closing\n")

    def test_hyphen_keys_normalized(self):
        doc = frontmatter.split("---\nalways-apply: true\n---\n")
        self.assertTrue(doc.meta["always_apply"])

    def test_coerce_list(self):
        self.assertEqual(frontmatter.coerce_list("a.md"), ["a.md"])
        self.assertEqual(frontmatter.coerce_list("a.md, b.md"), ["a.md", "b.md"])
        self.assertEqual(frontmatter.coerce_list(["a", "b"]), ["a", "b"])
        self.assertEqual(frontmatter.coerce_list(None), [])

    def test_coerce_bool(self):
        self.assertTrue(frontmatter.coerce_bool("yes"))
        self.assertFalse(frontmatter.coerce_bool("0"))
        self.assertTrue(frontmatter.coerce_bool(None, True))

    def test_coerce_int(self):
        self.assertEqual(frontmatter.coerce_int("12"), 12)
        self.assertEqual(frontmatter.coerce_int(None, 5), 5)
        self.assertEqual(frontmatter.coerce_int("x", 7), 7)


class TestSkill(unittest.TestCase):
    TEXT = (
        "---\n"
        "name: Deploy Service\n"
        "description: 把服务部署到测试环境\n"
        "triggers: [部署, deploy]\n"
        "keywords: [k8s]\n"
        "priority: 30\n"
        "dependencies: [test-run]\n"
        "provides: [k8s_rollout]\n"
        "requires_capabilities: [registry]\n"
        "requires_tools: [read_file]\n"
        "files: [checklist.md]\n"
        "---\n\n# 正文\n"
    )

    def test_parse(self):
        s = skillmd.parse(self.TEXT, "skills/deploy/SKILL.md")
        self.assertEqual(s.id, "deploy-service")
        self.assertEqual(s.priority, 30)
        self.assertEqual(s.dependencies, ["test-run"])
        self.assertEqual(s.triggers, ["部署", "deploy"])
        self.assertEqual(s.requires_tools, ["read_file"])
        self.assertEqual(s.files, ["skills/deploy/checklist.md"])

    def test_missing_description_falls_back_to_body(self):
        s = skillmd.parse("---\nname: x\n---\n\n第一段说明。\n", "a/SKILL.md")
        self.assertEqual(s.description, "第一段说明。")

    def test_no_id_uses_filename(self):
        s = skillmd.parse("---\ndescription: d\n---\n", "x/my-skill/SKILL.md")
        self.assertEqual(s.id, "my-skill")

    def test_slug(self):
        s = skillmd.parse("---\nname: 'Hello World!!'\n---\n", "a/SKILL.md")
        self.assertEqual(s.id, "hello-world")

    def test_validate_self_dependency(self):
        s = skillmd.parse("---\nname: a\nid: a\ndependencies: [a]\n---\n",
                          "a/SKILL.md")
        self.assertTrue(skillmd.validate(s))

    def test_validate_ok(self):
        s = skillmd.parse(self.TEXT, "skills/deploy/SKILL.md")
        self.assertEqual(skillmd.validate(s), [])

    def test_to_dict_json_safe(self):
        import json
        s = skillmd.parse(self.TEXT, "skills/deploy/SKILL.md")
        json.dumps(s.to_dict())


class TestAgents(unittest.TestCase):
    def test_scope_match(self):
        d = agentsmd.parse("---\nscope: [src/api]\n---\n", "src/api/AGENTS.md")
        self.assertTrue(d.applies_to("src/api"))
        self.assertTrue(d.applies_to("src/api/v2"))
        self.assertFalse(d.applies_to("src/web"))

    def test_no_scope_applies_everywhere(self):
        d = agentsmd.parse("---\nname: root\n---\n", "AGENTS.md")
        self.assertTrue(d.applies_to("anything"))

    def test_rules_extracted(self):
        d = agentsmd.parse("---\nstyle: tabs\nmax_line: 80\n"
                           "scope: [a]\nalways_apply: true\n---\n", "a/AGENTS.md")
        self.assertEqual(d.rules["style"], "tabs")
        self.assertEqual(d.rules["max_line"], 80)
        self.assertNotIn("scope", d.rules)
        self.assertNotIn("always_apply", d.rules)

    def test_explicit_rules_block(self):
        d = agentsmd.parse("---\nrules:\n  style: tabs\n---\n", "AGENTS.md")
        self.assertEqual(d.rules["style"], "tabs")

    def test_depth(self):
        self.assertEqual(agentsmd.parse("---\n---\n", "AGENTS.md").depth, 0)
        self.assertEqual(agentsmd.parse("---\n---\n", "a/b/AGENTS.md").depth, 2)

    def test_inheritance_nearest_wins(self):
        root = agentsmd.parse("---\nstyle: spaces\nmax: 100\n---\n", "AGENTS.md")
        sub = agentsmd.parse("---\nstyle: tabs\n---\n", "a/AGENTS.md")
        chain = agentsmd.InheritanceChain([root, sub])
        merged = chain.merged_rules()
        self.assertEqual(merged["style"], "tabs")
        self.assertEqual(merged["max"], 100)

    def test_conflict_detection(self):
        root = agentsmd.parse("---\nstyle: spaces\n---\n", "AGENTS.md")
        sub = agentsmd.parse("---\nstyle: tabs\n---\n", "a/AGENTS.md")
        conflicts = agentsmd.detect_conflicts([root, sub])
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["key"], "style")
        self.assertEqual(conflicts[0]["winner"], "a/AGENTS.md")

    def test_no_conflict_when_same(self):
        a = agentsmd.parse("---\nstyle: spaces\n---\n", "AGENTS.md")
        b = agentsmd.parse("---\nstyle: spaces\n---\n", "a/AGENTS.md")
        self.assertEqual(agentsmd.detect_conflicts([a, b]), [])


class TestMcpSpec(unittest.TestCase):
    def test_from_native(self):
        t = mcpspec.from_dict({
            "name": "read_file",
            "description": "读取。",
            "inputSchema": {"type": "object",
                            "properties": {"p": {"type": "string"}},
                            "required": ["p"]},
        })
        self.assertEqual(t.name, "read_file")
        self.assertEqual(t.required, ["p"])

    def test_from_openai_function(self):
        t = mcpspec.from_dict({"type": "function", "function": {
            "name": "f", "description": "d",
            "parameters": {"type": "object", "properties": {}}}})
        self.assertEqual(t.name, "f")

    def test_missing_name_raises(self):
        with self.assertRaises(SpecParseError):
            mcpspec.from_dict({"description": "x"})

    def test_bad_name_raises(self):
        with self.assertRaises(SpecParseError):
            mcpspec.from_dict({"name": "a b"})

    def test_required_missing_property_raises(self):
        with self.assertRaises(SpecParseError):
            mcpspec.canonical(mcpspec.from_dict({
                "name": "f", "parameters": {"type": "object",
                                            "properties": {},
                                            "required": ["ghost"]}}))

    def test_shrink_levels(self):
        t = mcpspec.from_dict({
            "name": "f", "description": "第一句。第二句很长" * 30,
            "parameters": {"type": "object", "properties": {
                "a": {"type": "string", "description": "参数说明。" * 20}},
                "required": ["a"]}})
        full = mcpspec.shrink(t, "full")
        brief = mcpspec.shrink(t, "brief")
        name_only = mcpspec.shrink(t, "name_only")
        self.assertIn("parameters", full)
        self.assertIn("parameters", brief)
        self.assertNotIn("parameters", name_only)
        self.assertLess(len(brief["description"]), len(full["description"]))

    def test_shrink_keeps_required(self):
        t = mcpspec.from_dict({
            "name": "f", "parameters": {"type": "object",
                                        "properties": {"a": {"type": "string"}},
                                        "required": ["a"]}})
        brief = mcpspec.shrink(t, "brief")
        self.assertEqual(brief["parameters"]["required"], ["a"])

    def test_dedupe_later_wins(self):
        a = mcpspec.from_dict({"name": "x", "server": "s1",
                               "parameters": {"properties": {"a": {}}}})
        b = mcpspec.from_dict({"name": "x", "server": "s2",
                               "parameters": {"properties": {"b": {}}}})
        out = mcpspec.dedupe([a, b])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].server, "s2")

    def test_conflicts(self):
        a = mcpspec.from_dict({"name": "x", "server": "s1",
                               "parameters": {"properties": {"a": {}}}})
        b = mcpspec.from_dict({"name": "x", "server": "s2",
                               "parameters": {"properties": {"b": {}}}})
        self.assertEqual(len(mcpspec.conflicts([a, b])), 1)

    def test_first_sentence(self):
        self.assertEqual(mcpspec.first_sentence("一句话。后面不要"), "一句话")
        self.assertTrue(mcpspec.first_sentence("x" * 300, 50).endswith("…"))

    def test_estimate_savings(self):
        t = mcpspec.from_dict({"name": "f", "description": "长描述。" * 50,
                               "parameters": {"properties": {}}})
        got = mcpspec.estimate_savings([t], "name_only")
        self.assertGreater(got["saved_percent"], 0)


if __name__ == "__main__":
    unittest.main()
