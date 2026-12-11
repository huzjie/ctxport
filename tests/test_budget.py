"""预算层测试：分级压缩、分配、降级顺序、异常。"""

from __future__ import annotations

import unittest

from ctxport.budget import allocator
from ctxport.errors import BudgetImpossible

BODY = """# 部署流程

先做 A，再做 B。这是核心步骤，必须保留。

## 步骤

1. 准备环境
2. 执行命令
3. 校验结果

## 示例

```bash
$ ctxport compile
ok
```

## 历史

v0.1 初版
"""


def _cfg(total=60000, strategy="shrink-flex", min_lines=3):
    return {"budget": {"total": total, "strategy": strategy,
                       "reserve": {"system": 100}, "min_shrink_lines": min_lines}}


class TestSections(unittest.TestCase):
    def test_split(self):
        secs = allocator.split_sections(BODY)
        self.assertEqual(secs[0].title, "部署流程")
        self.assertEqual([s.title for s in secs],
                         ["部署流程", "步骤", "示例", "历史"])

    def test_flex_classification(self):
        kinds = {s.title: s.kind for s in allocator.split_sections(BODY)}
        self.assertEqual(kinds["示例"], "flex")
        self.assertEqual(kinds["历史"], "flex")
        self.assertEqual(kinds["步骤"], "core")

    def test_fence_content_not_treated_as_heading(self):
        text = "# T\n\n```\n# 这行不是标题\n```\n"
        secs = allocator.split_sections(text)
        self.assertEqual(len(secs), 1)

    def test_trim_drops_flex(self):
        out = allocator.trim(BODY)
        self.assertIn("步骤", out)
        self.assertNotIn("历史", out)

    def test_outline_keeps_headings(self):
        # outline 保留结构（含 flex 段的标题），比 trim 略长一点是正常的；
        # 只有「比 trim 还长」时才退回 trim（单调性兜底）
        out = allocator.outline(BODY)
        self.assertIn("步骤", out)
        self.assertIn("先做 A", out)

    def test_outline_not_longer_than_input(self):
        self.assertLessEqual(len(allocator.outline(BODY)), len(BODY))

    def test_outline_drops_lone_fence(self):
        out = allocator.outline(BODY)
        self.assertNotIn("```", out)

    def test_head_falls_back_to_first_paragraph(self):
        out = allocator.head(BODY)
        self.assertEqual(out.strip(), "先做 A，再做 B。这是核心步骤，必须保留。")

    def test_head_uses_description(self):
        self.assertEqual(allocator.head(BODY, "给定描述").strip(), "给定描述")

    def test_degrade_monotonic(self):
        sizes = [len(allocator.degrade(BODY, lvl))
                 for lvl in allocator.LEVELS]
        self.assertEqual(sizes, sorted(sizes, reverse=True))


class TestAllocate(unittest.TestCase):
    def test_under_budget_no_action(self):
        items = [allocator.BudgetItem("a", "skills", BODY, 10, False)]
        alloc = allocator.allocate(items, _cfg())
        self.assertEqual(alloc.actions, [])
        self.assertLessEqual(alloc.used, alloc.available)

    def test_optional_shrunk_first(self):
        big = BODY + "x" * 4000
        items = [allocator.BudgetItem("core", "skills", BODY, 0, False),
                 allocator.BudgetItem("opt", "skills", big, 100, True)]
        alloc = allocator.allocate(items, _cfg(total=700, min_lines=2))
        keys = [a["key"] for a in alloc.actions]
        self.assertIn("opt", keys)
        self.assertNotIn("core", keys)

    def test_fail_strategy_raises(self):
        items = [allocator.BudgetItem("a", "skills", "x" * 20000, 1, False)]
        with self.assertRaises(Exception):
            allocator.allocate(items, _cfg(total=2000, strategy="fail"))

    def test_impossible_raises(self):
        # 「不可能」= 多个单元各自压到 head 后仍然超预算。
        # head 每项约 51~63 tokens，5 项 ≈ 280 tokens，可用 100 塞不下。
        items = [allocator.BudgetItem("i%d" % i, "skills", "内容" * 2000,
                                      1, False) for i in range(5)]
        with self.assertRaises(BudgetImpossible):
            allocator.allocate(items, _cfg(total=200, strategy="shrink-all"))

    def test_single_item_can_compress_to_head(self):
        # 40000 字的一段纯文本（无标题无空行）能靠兜底截断压到 200 字符
        items = [allocator.BudgetItem("a", "skills", "x" * 40000, 1, False)]
        alloc = allocator.allocate(items, _cfg(total=400, strategy="shrink-all"))
        self.assertLessEqual(alloc.used, alloc.available)

    def test_shrink_all_can_go_to_head(self):
        items = [allocator.BudgetItem("a", "skills", BODY + "x" * 3000, 1, False),
                 allocator.BudgetItem("b", "skills", BODY + "y" * 3000, 2, False)]
        alloc = allocator.allocate(items, _cfg(total=600, strategy="shrink-all",
                                              min_lines=2))
        self.assertLessEqual(alloc.used, alloc.available)
        self.assertTrue(any(a["to"] in ("trim", "outline", "head")
                            for a in alloc.actions))

    def test_by_kind(self):
        items = [allocator.BudgetItem("a", "skills", "abc", 1, False),
                 allocator.BudgetItem("b", "tools", "defg", 1, False)]
        got = allocator.by_kind(items)
        self.assertEqual(got["skills"]["count"], 1)
        self.assertEqual(got["tools"]["count"], 1)

    def test_report_lines(self):
        alloc = allocator.allocate(
            [allocator.BudgetItem("a", "skills", "abc")], _cfg())
        self.assertTrue(allocator.report(alloc))

    def test_simulate_restores_items(self):
        items = [allocator.BudgetItem("a", "skills", "x" * 30000, 1, False)]
        before = (items[0].cost, items[0].level)
        allocator.simulate(items, _cfg(total=500))
        self.assertEqual((items[0].cost, items[0].level), before)

    def test_headroom_never_negative(self):
        items = [allocator.BudgetItem("a", "skills", BODY)]
        alloc = allocator.allocate(items, _cfg())
        self.assertGreaterEqual(alloc.headroom, 0)


if __name__ == "__main__":
    unittest.main()
