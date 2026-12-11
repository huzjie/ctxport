"""配置层测试：合并语义、类型校验、profile、错误提示。"""

from __future__ import annotations

import unittest

from ctxport.config import loader, merge
from ctxport.config import schema as cfg_schema
from ctxport.errors import ConfigRefError, ConfigSchemaError


class TestMerge(unittest.TestCase):
    def test_dict_deep(self):
        got = merge.deep_merge({"a": {"b": 1, "c": 2}}, {"a": {"c": 3}})
        self.assertEqual(got, {"a": {"b": 1, "c": 3}})

    def test_list_replaced_not_appended(self):
        got = merge.deep_merge({"x": [1, 2, 3]}, {"x": [9]})
        self.assertEqual(got["x"], [9])

    def test_list_appended_with_plus_key(self):
        got = merge.deep_merge({"x": [1]}, {"x+": [2, 3]})
        self.assertEqual(got["x"], [1, 2, 3])

    def test_none_skipped(self):
        got = merge.deep_merge({"a": 1, "b": 2}, {"a": None})
        self.assertEqual(got["a"], 1)

    def test_input_not_mutated(self):
        base = {"a": {"b": 1}}
        merge.deep_merge(base, {"a": {"b": 2}})
        self.assertEqual(base["a"]["b"], 1)

    def test_flatten_and_diff(self):
        flat = merge.flatten({"a": {"b": [1, 2]}})
        self.assertIn("a.b[0]", flat)
        diffs = merge.diff({"a": 1}, {"a": 2})
        self.assertEqual(diffs, [("a", 1, 2)])


class TestValidate(unittest.TestCase):
    def test_defaults(self):
        cfg = cfg_schema.validate({})
        self.assertEqual(cfg["budget"]["total"], 60000)
        self.assertEqual(cfg["layers"], ["agents", "skills", "tools", "files"])

    def test_unknown_top_key_raises(self):
        with self.assertRaises(ConfigSchemaError):
            cfg_schema.validate({"budgte": {}})

    def test_total_too_small(self):
        with self.assertRaises(ConfigSchemaError):
            cfg_schema.validate({"budget": {"total": 100}})

    def test_strategy_invalid(self):
        with self.assertRaises(ConfigSchemaError):
            cfg_schema.validate({"budget": {"strategy": "whatever"}})

    def test_layers_unknown(self):
        with self.assertRaises(ConfigSchemaError):
            cfg_schema.validate({"layers": ["agents", "bogus"]})

    def test_layers_duplicate(self):
        with self.assertRaises(ConfigSchemaError):
            cfg_schema.validate({"layers": ["agents", "agents"]})

    def test_type_error_message_has_field(self):
        try:
            cfg_schema.validate({"budget": {"total": "abc"}})
        except ConfigSchemaError as exc:
            self.assertIn("budget.total", str(exc))
        else:
            self.fail("应当抛错")

    def test_tool_source_string_normalized(self):
        cfg = cfg_schema.validate({"tools": {"sources": ["a/mcp.json"]}})
        self.assertEqual(cfg["tools"]["sources"][0]["path"], "a/mcp.json")

    def test_tool_source_missing_path(self):
        with self.assertRaises(ConfigSchemaError):
            cfg_schema.validate({"tools": {"sources": [{"server": "x"}]}})

    def test_detail_one_of(self):
        with self.assertRaises(ConfigSchemaError):
            cfg_schema.validate({"tools": {"detail": "tiny"}})

    def test_hard_cap_range(self):
        with self.assertRaises(ConfigSchemaError):
            cfg_schema.validate({"budget": {"hard_cap_ratio": 1.5}})

    def test_describe(self):
        cfg = cfg_schema.validate({"budget": {"total": 30000}})
        self.assertTrue(any("30000" in line for line in cfg_schema.describe(cfg)))

    def test_profile_merge(self):
        cfg = cfg_schema.validate({"profiles": {"ci": {"budget": {"total": 9000}}}})
        got = cfg_schema.resolve_profile(cfg, "ci")
        self.assertEqual(got["budget"]["total"], 9000)

    def test_profile_missing(self):
        cfg = cfg_schema.validate({})
        with self.assertRaises(ConfigRefError):
            cfg_schema.resolve_profile(cfg, "nope")


class TestLoader(unittest.TestCase):
    def test_unknown_config_path(self):
        with self.assertRaises(Exception):
            loader.load(".", "/definitely/not/here.yaml")

    def test_load_explicit(self):
        import tempfile, os
        fd, path = tempfile.mkstemp(suffix=".yaml")
        os.close(fd)
        with open(path, "w", encoding="utf-8") as f:
            f.write("version: 1\nbudget:\n  total: 12345\n")
        try:
            lc = loader.load(".", path)
            self.assertEqual(lc.data["budget"]["total"], 12345)
        finally:
            os.unlink(path)

    def test_cli_override(self):
        lc = loader.load(".", None, None, {"budget": {"total": 7777}})
        self.assertEqual(lc.data["budget"]["total"], 7777)


if __name__ == "__main__":
    unittest.main()
