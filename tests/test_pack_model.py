# -*- coding: utf-8 -*-
"""pack.model / splitter 的单元测试。"""

from __future__ import annotations

import unittest

from ctxport.pack import model, splitter


SAMPLE = """---
name: deploy
triggers: [部署, deploy]
---

# 部署流程

把服务部署到测试环境。

## 前置条件

必须有 cluster-admin 权限。

## 步骤

1. 构建镜像
2. helm upgrade

## 示例

```bash
helm upgrade --install app ./chart
```
"""


class TestFrontmatter(unittest.TestCase):
    def test_strip(self):
        front, body = splitter.strip_frontmatter(SAMPLE)
        self.assertIn("triggers", front)
        self.assertNotIn("triggers", body)
        self.assertTrue(body.startswith("# 部署流程"))

    def test_no_frontmatter(self):
        front, body = splitter.strip_frontmatter("# 标题\n正文")
        self.assertEqual(front, "")
        self.assertEqual(body, "# 标题\n正文")

    def test_unclosed_keeps_all(self):
        """未闭合的 `---` 不能把整篇正文当 frontmatter 吞掉。"""
        front, body = splitter.strip_frontmatter("---\nname: x")
        self.assertEqual(front, "")
        self.assertIn("name: x", body)


class TestClassify(unittest.TestCase):
    def test_must_wins_over_optional(self):
        """『安全约束与示例』同时命中两类，必须是 must。"""
        self.assertEqual(splitter.classify("安全约束与示例"), model.KIND_MUST)

    def test_optional(self):
        self.assertEqual(splitter.classify("示例代码"), model.KIND_OPTIONAL)

    def test_index(self):
        self.assertEqual(splitter.classify("目录索引"), model.KIND_INDEX)

    def test_default_is_reference(self):
        self.assertEqual(splitter.classify("一些补充说明"), model.KIND_REFERENCE)


class TestSlug(unittest.TestCase):
    def test_chinese_preserved(self):
        self.assertEqual(splitter.slugify("步骤 1：构建镜像"), "步骤-1-构建镜像")

    def test_punctuation_dropped(self):
        self.assertEqual(splitter.slugify("A/B?C"), "a-b-c")

    def test_empty_gets_fallback(self):
        self.assertEqual(splitter.slugify("???"), "section")


class TestSplit(unittest.TestCase):
    def test_counts(self):
        p = splitter.split_skill("deploy", SAMPLE)
        self.assertEqual(len(p.fragments), 4)
        self.assertEqual(p.entry, "overview")

    def test_first_is_must(self):
        p = splitter.split_skill("deploy", SAMPLE)
        self.assertEqual(p.ordered[0].kind, model.KIND_MUST)

    def test_code_fence_not_split(self):
        """代码块里的 `## ` 不能当标题。"""
        body = "# T\n\n## A\n\n```md\n## 不是标题\n```\n"
        p = splitter.split_skill("t", body)
        self.assertEqual(len(p.fragments), 2)

    def test_duplicate_headings_get_unique_ids(self):
        body = "# T\n\n## 步骤\n\na\n\n## 步骤\n\nb\n"
        p = splitter.split_skill("t", body)
        ids = [f.fid for f in p.ordered]
        self.assertEqual(len(ids), len(set(ids)))

    def test_empty_body_rejected(self):
        with self.assertRaises(splitter.PackError):
            splitter.split_skill("t", "   ")

    def test_validate_clean(self):
        p = splitter.split_skill("deploy", SAMPLE)
        self.assertEqual(p.validate(), [])


class TestRebalance(unittest.TestCase):
    def test_lowers_must_ratio(self):
        body = "# T\n\n" + "\n\n".join(
            "## 步骤%d\n\n%s" % (i, "内容 " * 100) for i in range(6))
        p = splitter.split_skill("t", body)
        before = sum(f.tokens for f in p.of_kind(model.KIND_MUST))
        splitter.rebalance(p, max_must_ratio=0.5)
        after = sum(f.tokens for f in p.of_kind(model.KIND_MUST))
        self.assertLess(after, before)

    def test_fingerprint_updated(self):
        """rebalance 改了 kind 必须重算指纹，否则 validate 会报错。"""
        body = "# T\n\n" + "\n\n".join(
            "## 步骤%d\n\n%s" % (i, "内容 " * 100) for i in range(6))
        p = splitter.split_skill("t", body)
        old_fp = p.fingerprint
        splitter.rebalance(p, max_must_ratio=0.3)
        self.assertNotEqual(old_fp, p.fingerprint)
        self.assertEqual(p.validate(), [])


class TestPackModel(unittest.TestCase):
    def _pack(self):
        return splitter.split_skill("x", SAMPLE)

    def test_roundtrip(self):
        p = self._pack()
        back = model.Pack.from_dict(p.to_dict())
        self.assertEqual(back.fingerprint, p.fingerprint)
        self.assertEqual(len(back.fragments), len(p.fragments))

    def test_fingerprint_stable_across_instance(self):
        """同样内容两次构建，指纹必须一致（否则缓存永远不命中）。"""
        a = self._pack()
        b = self._pack()
        self.assertEqual(a.fingerprint, b.fingerprint)

    def test_fingerprint_changes_with_content(self):
        a = self._pack()
        b = splitter.split_skill("x", SAMPLE.replace("构建镜像", "构建镜像（改）"))
        self.assertNotEqual(a.fingerprint, b.fingerprint)

    def test_bad_schema_rejected(self):
        with self.assertRaises(model.PackError):
            model.Pack.from_dict({"schema": "other/9", "pack_id": "x",
                                  "fragments": []})

    def test_validate_detects_missing_entry(self):
        p = self._pack()
        p.entry = "不存在"
        self.assertTrue(any("entry" in m for m in p.validate()))

    def test_validate_detects_dup_fid(self):
        p = self._pack()
        p.fragments[1].fid = p.fragments[0].fid
        self.assertTrue(any("重复" in m for m in p.validate()))

    def test_droppable_order(self):
        p = self._pack()
        kinds = [f.kind for f in p.droppable()]
        if model.KIND_OPTIONAL in kinds and model.KIND_REFERENCE in kinds:
            self.assertLess(kinds.index(model.KIND_OPTIONAL),
                            kinds.index(model.KIND_REFERENCE))


class TestBudgetSplit(unittest.TestCase):
    def test_must_always_kept(self):
        p = splitter.split_skill("deploy", SAMPLE)
        keep, drop = model.token_budget_split(p, 0)
        self.assertTrue(all(f.kind == model.KIND_MUST for f in keep))

    def test_drop_listed(self):
        p = splitter.split_skill("deploy", SAMPLE)
        keep, drop = model.token_budget_split(p, 10)
        self.assertEqual(len(keep) + len(drop), len(p.fragments))


class TestShard(unittest.TestCase):
    def test_uses_forward_slash(self):
        s = model.integrity_shard("abcdef123456")
        self.assertEqual(s, "ab/cd")
        self.assertNotIn("\\", s)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
