"""工具层测试：路径、glob、LCG、token 估算、哈希、模板、YAML、JSON。"""

from __future__ import annotations

import os
import unittest

from ctxport.util import (globre, hashing, jsonx, lcg, paths, template,
                          tokencount, yamlite)


class TestPaths(unittest.TestCase):
    def test_normalize_folds_dot(self):
        self.assertEqual(paths.normalize("./a/./b"), "a/b")
        self.assertEqual(paths.normalize("a//b"), "a/b")
        self.assertEqual(paths.normalize(""), ".")

    def test_normalize_parent(self):
        self.assertEqual(paths.normalize("a/b/../c"), "a/c")
        self.assertEqual(paths.normalize("../a"), "../a")
        self.assertEqual(paths.normalize("/../a"), "/a")

    def test_normalize_backslash(self):
        self.assertEqual(paths.normalize("a\\b\\c"), "a/b/c")

    def test_is_within_segment_boundary(self):
        # 关键用例：/a/bc 不在 /a/b 里
        self.assertFalse(paths.is_within("/a/b", "/a/bc"))
        self.assertTrue(paths.is_within("/a/b", "/a/b/c"))
        self.assertTrue(paths.is_within("/a/b", "/a/b"))

    def test_join(self):
        self.assertEqual(paths.join("a", "b"), "a/b")
        self.assertEqual(paths.join("a", "b", "..", "c"), "a/c")

    def test_relpath(self):
        self.assertEqual(paths.relpath(".", "AGENTS.md"), "AGENTS.md")
        self.assertEqual(paths.relpath("/r", "/r/a/b"), "a/b")

    def test_split_ext(self):
        self.assertEqual(paths.split_ext("a.tar.gz"), ("a.tar", ".gz"))
        self.assertEqual(paths.split_ext(".gitignore"), (".gitignore", ""))

    def test_safe_resolve_blocks_escape(self):
        root = os.path.abspath(".")
        self.assertIsNone(paths.safe_resolve(root, "../secret"))
        self.assertIsNotNone(paths.safe_resolve(root, "setup.py"))

    def test_ancestors(self):
        self.assertEqual(paths.ancestors("a/b/c"), ["a/b", "a"])


class TestGlobre(unittest.TestCase):
    def test_star_not_cross_slash(self):
        self.assertTrue(globre.matches("src/*.py", "src/a.py"))
        self.assertFalse(globre.matches("src/*.py", "src/a/b.py"))

    def test_double_star(self):
        self.assertTrue(globre.matches("src/**/*.py", "src/a/b/c.py"))
        self.assertTrue(globre.matches("src/**/x.py", "src/x.py"))
        self.assertTrue(globre.matches("**/*.md", "README.md"))

    def test_char_class(self):
        self.assertTrue(globre.matches("[abc]*.md", "b1.md"))
        self.assertFalse(globre.matches("[!abc]*.md", "b1.md"))
        self.assertTrue(globre.matches("[a-z].log", "q.log"))

    def test_question(self):
        self.assertTrue(globre.matches("a?.md", "ab.md"))
        self.assertFalse(globre.matches("a?.md", "abb.md"))

    def test_rules_later_wins(self):
        rules = ["docs/**", "!docs/private/**"]
        self.assertTrue(globre.apply_rules(rules, "docs/x.md"))
        self.assertFalse(globre.apply_rules(rules, "docs/private/x.md"))

    def test_unclosed_class_raises(self):
        with self.assertRaises(Exception):
            globre.matches("a[b.md", "ax.md")


class TestLcg(unittest.TestCase):
    def test_deterministic_across_instances(self):
        a = lcg.Lcg(42)
        b = lcg.Lcg(42)
        self.assertEqual([a.next_u32() for _ in range(20)],
                         [b.next_u32() for _ in range(20)])

    def test_known_sequence_is_pinned(self):
        # 钉住前 8 个值：任何实现改动都会立刻被抓到。
        # 这些值是 LCG 参数 (1664525, 1013904223) 下的真实输出，
        # 不是「跑一遍抄下来」——重算验证过 state 递推。
        r = lcg.Lcg(0)
        got = [r.next_u32() for _ in range(8)]
        self.assertEqual(got, [1013904223, 1196435762, 3519870697,
                               2868466484, 1649599747, 2670642822,
                               1476291629, 2748932008])

    def test_below_range(self):
        r = lcg.Lcg(7)
        for _ in range(500):
            self.assertLess(r.below(10), 10)
        self.assertGreaterEqual(r.below(10), 0)

    def test_below_zero_raises(self):
        with self.assertRaises(ValueError):
            lcg.Lcg(1).below(0)

    def test_shuffle_is_permutation(self):
        items = list(range(30))
        r = lcg.Lcg(11)
        r.shuffle(items)
        self.assertEqual(sorted(items), list(range(30)))

    def test_seed_from_text_stable(self):
        self.assertEqual(lcg.seed_from_text("abc"), lcg.seed_from_text("abc"))
        self.assertNotEqual(lcg.seed_from_text("abc"), lcg.seed_from_text("abd"))

    def test_bucket_stable(self):
        self.assertEqual(lcg.bucket_of("x/y"), lcg.bucket_of("x/y"))
        self.assertLess(lcg.bucket_of("x/y", 7), 7)


class TestTokenCount(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(tokencount.estimate(""), 0)

    def test_cjk_costlier_than_ascii(self):
        self.assertGreater(tokencount.estimate("中文"), tokencount.estimate("ab"))

    def test_monotonic(self):
        base = "hello world " * 10
        self.assertLessEqual(tokencount.estimate(base),
                             tokencount.estimate(base + "x"))

    def test_lines_of(self):
        self.assertEqual(tokencount.lines_of(""), 0)
        self.assertEqual(tokencount.lines_of("a"), 1)
        self.assertEqual(tokencount.lines_of("a\nb\n"), 2)

    def test_collapse_ws(self):
        self.assertEqual(tokencount.collapse_ws("  a\n\n b  "), "a b")


class TestHashing(unittest.TestCase):
    def test_fold_avoids_collision(self):
        self.assertNotEqual(hashing.fold("ab", "c"), hashing.fold("a", "bc"))

    def test_merkle_order_insensitive(self):
        self.assertEqual(hashing.merkle(["a", "b"]), hashing.merkle(["b", "a"]))

    def test_hamming(self):
        self.assertEqual(hashing.hamming_hex("ff", "f0"), 4)
        self.assertEqual(hashing.hamming_hex("f", "ff"), -1)


class TestTemplate(unittest.TestCase):
    def test_var_and_default(self):
        res = template.render("a{{x}}b{{y | default: 'z'}}", {"x": "1"})
        self.assertEqual(res.text, "a1bz")

    def test_section_list(self):
        res = template.render("{{#items}}<{{n}}>{{/items}}",
                              {"items": [{"n": 1}, {"n": 2}]})
        self.assertEqual(res.text, "<1><2>")

    def test_inverted(self):
        res = template.render("{{^x}}none{{/x}}", {})
        self.assertEqual(res.text, "none")

    def test_section_false_hides(self):
        res = template.render("{{#x}}yes{{/x}}", {"x": False})
        self.assertEqual(res.text, "")

    def test_deep_rounds(self):
        ctx = {"a": "{{b}}", "b": "final"}
        self.assertEqual(template.render_deep("{{a}}", ctx).text, "final")

    def test_cycle_raises(self):
        ctx = {"a": "{{b}}", "b": "{{a}}"}
        with self.assertRaises(Exception):
            template.render_deep("{{a}}", ctx)

    def test_validate_balanced(self):
        self.assertEqual(template.validate_template(
            "{{#a}}{{#b}}x{{/b}}{{/a}}"), [])

    def test_validate_unbalanced(self):
        self.assertTrue(template.validate_template("{{#a}}{{#b}}x{{/a}}{{/b}}"))

    def test_validate_unclosed(self):
        self.assertTrue(template.validate_template("{{#a}}x"))

    def test_iteration_var_not_top_level(self):
        tpl = "{{#items}}{{name}}{{/items}}"
        self.assertEqual(template.top_level_vars(tpl), [])

    def test_comment_ignored(self):
        self.assertEqual(template.validate_template("{{! 这里有 {{ 花括号 }}"), [])

    def test_unknown_expression(self):
        self.assertTrue(template.validate_template("{{ x + 1 }}"))


class TestYamlite(unittest.TestCase):
    def test_scalars(self):
        data = yamlite.parse("a: 1\nb: 2.5\nc: true\nd: null\ne: 'x'\n")
        self.assertEqual(data, {"a": 1, "b": 2.5, "c": True, "d": None, "e": "x"})

    def test_nested(self):
        data = yamlite.parse("a:\n  b:\n    c: 1\n")
        self.assertEqual(data["a"]["b"]["c"], 1)

    def test_seq(self):
        data = yamlite.parse("xs:\n  - 1\n  - 2\n")
        self.assertEqual(data["xs"], [1, 2])

    def test_seq_of_maps(self):
        data = yamlite.parse("xs:\n  - id: a\n    n: 1\n  - id: b\n")
        self.assertEqual(data["xs"][0]["n"], 1)
        self.assertEqual(data["xs"][1]["id"], "b")

    def test_flow(self):
        data = yamlite.parse("a: [1, two, \"3\"]\nb: {x: 1, y: z}\n")
        self.assertEqual(data["a"], [1, "two", "3"])
        self.assertEqual(data["b"], {"x": 1, "y": "z"})

    def test_block_scalar(self):
        data = yamlite.parse("a: |\n  l1\n  l2\n")
        self.assertEqual(data["a"], "l1\nl2\n")

    def test_comment_stripped(self):
        data = yamlite.parse("a: 1 # tail\n# full\nb: 2\n")
        self.assertEqual(data, {"a": 1, "b": 2})

    def test_comment_in_quotes_kept(self):
        data = yamlite.parse("a: 'x # not comment'\n")
        self.assertEqual(data["a"], "x # not comment")

    def test_tab_indent_rejected(self):
        with self.assertRaises(Exception):
            yamlite.parse("a:\n\tb: 1\n")

    def test_anchor_rejected(self):
        with self.assertRaises(Exception):
            yamlite.parse("a: &x 1\n")

    def test_multidoc_rejected(self):
        with self.assertRaises(Exception):
            yamlite.parse("a: 1\n---\nb: 2\n")

    def test_empty(self):
        self.assertIsNone(yamlite.parse(""))


class TestJsonx(unittest.TestCase):
    def test_comments(self):
        self.assertEqual(jsonx.loads('{"a":1 // c\n}'), {"a": 1})

    def test_block_comment(self):
        self.assertEqual(jsonx.loads('{"a": /* x */ 1}'), {"a": 1})

    def test_trailing_comma(self):
        self.assertEqual(jsonx.loads('{"a":[1,2,],}'), {"a": [1, 2]})

    def test_url_in_string_preserved(self):
        got = jsonx.loads('{"u":"http://x/y" // tail\n}')
        self.assertEqual(got["u"], "http://x/y")

    def test_stable_dumps(self):
        self.assertEqual(jsonx.dumps_stable({"b": 1, "a": 2}),
                         jsonx.dumps_stable({"a": 2, "b": 1}))

    def test_type_name_bool_before_int(self):
        self.assertEqual(jsonx.type_name(True), "boolean")
        self.assertEqual(jsonx.type_name(1), "integer")

    def test_dig(self):
        self.assertEqual(jsonx.dig({"a": {"b": 1}}, "a.b"), 1)
        self.assertIsNone(jsonx.dig({"a": {}}, "a.b"))


if __name__ == "__main__":
    unittest.main()
