# -*- coding: utf-8 -*-
"""loader / refs / linker / resolver / gc 的单元测试。

这一层覆盖的是「决策正确性」：装了什么、没装什么、为什么。
比完整性更容易出隐蔽 bug —— 完整性错了会报错，决策错了只是效果变差。
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest

from ctxport.pack import gc as gc_mod
from ctxport.pack import linker
from ctxport.pack import loader as L
from ctxport.pack import metrics
from ctxport.pack import refs as R
from ctxport.pack import resolver
from ctxport.pack import splitter
from ctxport.pack import store as store_mod


BIG = """# 大技能

概要说明。

## 前置条件

必须有权限。

## 步骤

""" + "\n".join("%d. 第 %d 步做点事情" % (i, i) for i in range(1, 30)) + """

## 示例

""" + "示例内容很多。\n" * 40


class TestRefs(unittest.TestCase):
    def test_basic(self):
        r = R.parse_body("先看 @pack:deploy 再继续")
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0].pack, "deploy")
        self.assertEqual(r[0].fragment, "")

    def test_with_fragment(self):
        r = R.parse_body("@pack:deploy#步骤")
        self.assertEqual(r[0].fragment, "步骤")

    def test_escape(self):
        self.assertEqual(R.parse_body("邮件 @@pack:x 是转义"), [])

    def test_inline_code_skipped(self):
        self.assertEqual(R.parse_body("写法 `@pack:x` 不生效"), [])

    def test_fence_skipped(self):
        self.assertEqual(R.parse_body("```\n@pack:x\n```"), [])

    def test_angle_quoted(self):
        r = R.parse_body("@pack:<my pack>#<frag 1>")
        self.assertEqual(r[0].pack, "my pack")
        self.assertEqual(r[0].fragment, "frag 1")

    def test_position(self):
        r = R.parse_body("abc\n  @pack:x")
        self.assertEqual(r[0].line, 2)
        self.assertEqual(r[0].col, 3)

    def test_unclosed_angle(self):
        with self.assertRaises(R.RefError):
            R.parse_body("@pack:<abc")

    def test_rewrite(self):
        out = R.rewrite("A @pack:x B", {"@pack:x": "X"})
        self.assertEqual(out, "A X B")

    def test_rewrite_skips_fence(self):
        out = R.rewrite("```\n@pack:x\n```", {"@pack:x": "X"})
        self.assertIn("@pack:x", out)

    def test_unresolved(self):
        refs = R.parse_body("@pack:a @pack:b")
        bad = R.unresolved(refs, known_packs={"a"})
        self.assertEqual(len(bad), 1)
        self.assertEqual(bad[0].pack, "b")


class TestResolver(unittest.TestCase):
    def _table(self):
        from ctxport.pack import model
        packs = [
            model.Pack("deploy", "deploy", "overview", [
                model.Fragment("overview", "must", "o", "x", 1, 0)],
                meta={"aliases": ["部署"]}),
            model.Pack("rollout-k8s", "rollout-k8s", "overview", [
                model.Fragment("overview", "must", "o", "x", 1, 0)],
                meta={"aliases": ["k8s"]}),
        ]
        return resolver.AliasTable().from_packs(packs)

    def test_exact(self):
        self.assertEqual(self._table().resolve("deploy"), "deploy")

    def test_alias(self):
        self.assertEqual(self._table().resolve("k8s"), "rollout-k8s")

    def test_chinese_alias(self):
        self.assertEqual(self._table().resolve("部署"), "deploy")

    def test_prefix_unique(self):
        self.assertEqual(self._table().resolve("roll"), "rollout-k8s")

    def test_missing(self):
        with self.assertRaises(resolver.AliasError):
            self._table().resolve("nope")

    def test_ambiguous_alias(self):
        from ctxport.pack import model
        t = resolver.AliasTable()
        t.add("a", ["dup"])
        t.add("b", ["dup"])
        with self.assertRaises(resolver.AliasError) as ctx:
            t.resolve("dup")
        self.assertIn("歧义", str(ctx.exception))

    def test_collisions(self):
        t = resolver.AliasTable()
        t.add("a", ["x"])
        t.add("b", ["x"])
        self.assertIn("x", t.collisions())

    def test_split_target(self):
        self.assertEqual(resolver.split_target("a#b"), ("a", "b"))
        self.assertEqual(resolver.split_target("a"), ("a", ""))


class TestLinker(unittest.TestCase):
    def test_edges(self):
        g = linker.LinkGraph()
        g.scan_body("a", "见 @pack:b")
        g.scan_body("b", "")
        self.assertEqual(g.edges(), [("a", "b")])

    def test_topo_dependency_first(self):
        g = linker.LinkGraph()
        g.scan_body("a", "@pack:b")
        g.scan_body("b", "@pack:c")
        g.scan_body("c", "")
        order = g.topo_order()
        self.assertLess(order.index("c"), order.index("b"))
        self.assertLess(order.index("b"), order.index("a"))

    def test_cycle_detected(self):
        g = linker.LinkGraph()
        g.scan_body("a", "@pack:b")
        g.scan_body("b", "@pack:a")
        self.assertTrue(g.find_cycles())

    def test_assert_acyclic_raises(self):
        g = linker.LinkGraph()
        g.scan_body("a", "@pack:a")
        with self.assertRaises(linker.CycleError):
            g.assert_acyclic()

    def test_self_loop_ignored_as_edge(self):
        g = linker.LinkGraph()
        g.scan_body("a", "@pack:a")
        self.assertEqual(g.edges(), [])

    def test_dangling(self):
        g = linker.LinkGraph()
        g.scan_body("a", "@pack:ghost")
        self.assertEqual(g.dangling(), ["ghost"])

    def test_closure(self):
        g = linker.LinkGraph()
        g.scan_body("a", "@pack:b")
        g.scan_body("b", "@pack:c")
        g.scan_body("c", "")
        self.assertEqual(sorted(g.closure("a")), ["b", "c"])

    def test_closure_depth_limit(self):
        g = linker.LinkGraph()
        for i in range(10):
            g.scan_body("n%d" % i, "@pack:n%d" % (i + 1))
        g.scan_body("n10", "")
        self.assertLessEqual(len(g.closure("n0", max_depth=3)), 3)

    def test_load_order(self):
        g = linker.LinkGraph()
        g.scan_body("a", "@pack:b")
        g.scan_body("b", "")
        order = g.load_order(["a"])
        self.assertEqual(order, ["b", "a"])

    def test_stats(self):
        g = linker.LinkGraph()
        g.scan_body("a", "@pack:b")
        g.scan_body("b", "")
        st = g.stats()
        self.assertEqual(st["nodes"], 2)


class TestLoader(unittest.TestCase):
    def _packs(self):
        return {
            "big": splitter.split_skill("big", BIG),
            "small": splitter.split_skill(
                "small", "# 小\n\n简短。\n\n## 步骤\n\n1. 做事\n"),
        }

    def test_full_load(self):
        ld = L.Loader(packs=self._packs())
        r = ld.load("big")
        p = self._packs()["big"]
        self.assertFalse(r.degraded)
        self.assertEqual(len(r.fragments), len(p.fragments))

    def test_budget_degrade(self):
        ld = L.Loader(packs=self._packs())
        r = ld.load("big", budget=40)
        modes = {f.mode for f in r.fragments}
        self.assertTrue(r.degraded)
        self.assertTrue(modes & {L.RENDER_MODE_HEAD, L.RENDER_MODE_INDEX})

    def test_must_kept_even_over_budget(self):
        ld = L.Loader(packs=self._packs())
        r = ld.load("big", budget=1)
        self.assertTrue(any(f.kind == "must" for f in r.fragments))

    def test_specific_fragment(self):
        ld = L.Loader(packs=self._packs())
        r = ld.load("big", fragments=["示例"])
        ids = [f.fid for f in r.fragments]
        self.assertIn("示例", ids)

    def test_unknown_fragment_reported(self):
        ld = L.Loader(packs=self._packs())
        r = ld.load("big", fragments=["不存在"])
        self.assertTrue(r.unresolved)

    def test_unknown_pack_raises(self):
        ld = L.Loader(packs=self._packs())
        with self.assertRaises(store_mod.StoreError):
            ld.load("nope")

    def test_expand_unresolved_marked(self):
        p = splitter.split_skill("a", "# A\n\n见 @pack:ghost\n")
        ld = L.Loader(packs={"a": p})
        r = ld.load("a")
        self.assertTrue(r.unresolved)
        self.assertIn("未解析", r.text)

    def test_expand_real(self):
        packs = {
            "b": splitter.split_skill("b", "# B\n\nB 的正文内容。\n"),
            "a": splitter.split_skill("a", "# A\n\n见 @pack:b\n"),
        }
        ld = L.Loader(packs=packs)
        r = ld.load("a")
        self.assertIn("B 的正文内容", r.text)
        self.assertEqual(r.unresolved, [])

    def test_self_reference_truncated(self):
        p = splitter.split_skill("a", "# A\n\n见 @pack:a\n")
        ld = L.Loader(packs={"a": p})
        r = ld.load("a")
        self.assertIn("自引用已截断", r.text)

    def test_load_many_shares_budget(self):
        """load_many 必须让「总消耗」明显低于「各自全文之和」。

        不断言严格 ≤ total_budget：必须片段按设计可以超支，
        这才是正确行为（不能因为预算紧就丢掉前置条件）。
        断言的是「预算机制真的起作用了」这个可观察事实。
        """
        packs = self._packs()
        full = sum(p.tokens for p in packs.values())
        ld = L.Loader(packs=packs)
        out = ld.load_many(["big", "small"], total_budget=60)
        self.assertEqual(len(out), 2)
        self.assertLess(sum(r.tokens for r in out), full)

    def test_render_meta(self):
        ld = L.Loader(packs=self._packs())
        r = ld.load("small")
        text = L.Loader.render(r, with_meta=True)
        self.assertIn("pack", text)

    def test_heads_short_passthrough(self):
        self.assertEqual(L._heads("很短"), "很短")

    def test_heads_target_tokens(self):
        h = L._heads("这是一个很长的句子。" * 20, target_tokens=6)
        from ctxport.util import tokencount
        self.assertLessEqual(tokencount.estimate(h), 6)

    def test_report_records(self):
        ld = L.Loader(packs=self._packs())
        ld.load("big", budget=30)
        s = ld.report.summary()
        self.assertEqual(s["loads"], 1)
        self.assertIn("hit_rate", s)


class TestMetrics(unittest.TestCase):
    def _pack(self):
        return splitter.split_skill("big", BIG)

    def test_index_cost(self):
        self.assertEqual(metrics.index_cost(self._pack(), "none"), 0)
        self.assertGreater(metrics.index_cost(self._pack(), "brief"), 0)

    def test_estimate(self):
        est = metrics.estimate_savings([self._pack()], selected=1,
                                       budget=200)
        self.assertGreater(est["full"], est["index"])
        self.assertGreater(est["ratio_vs_full"], 0)

    def test_estimate_empty(self):
        self.assertEqual(metrics.estimate_savings([])["packs"], 0)

    def test_must_ratio_range(self):
        r = metrics.must_ratio(self._pack())
        self.assertTrue(0.0 <= r <= 1.0)

    def test_unknown_baseline(self):
        rep = metrics.LoadReport()
        with self.assertRaises(ValueError):
            rep.savings(vs="bogus")

    def test_hot_packs(self):
        rep = metrics.LoadReport()
        p = self._pack()
        rep.record(p, loaded_tokens=10)
        rep.record(p, loaded_tokens=20)
        rows = metrics.hot_packs(rep)
        self.assertEqual(rows[0]["pack"], "big")
        self.assertEqual(rows[0]["loads"], 2)


class TestGc(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ctxport-gc-")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_dry_run_deletes_nothing(self):
        s = store_mod.PackStore(self.dir)
        s.put(splitter.split_skill("a", BIG).to_dict())
        plan = gc_mod.plan(s, reachable_addrs=[], grace_days=0)
        out = gc_mod.collect(s, plan, apply=False)
        self.assertEqual(out["deleted"], 0)
        self.assertEqual(len(s.addresses()), 1)

    def test_reachable_kept(self):
        s = store_mod.PackStore(self.dir)
        addr = s.put(splitter.split_skill("a", BIG).to_dict())
        plan = gc_mod.plan(s, reachable_addrs=[addr], grace_days=0)
        self.assertIn(addr, plan.keep)

    def test_grace_keeps_new(self):
        s = store_mod.PackStore(self.dir)
        addr = s.put(splitter.split_skill("a", BIG).to_dict())
        plan = gc_mod.plan(s, reachable_addrs=[], grace_days=7)
        self.assertIn(addr, plan.keep)

    def test_apply_deletes(self):
        s = store_mod.PackStore(self.dir)
        addr = s.put(splitter.split_skill("a", BIG).to_dict())
        plan = gc_mod.plan(s, reachable_addrs=[], grace_days=0,
                           now=time.time() + 86400 * 30)
        out = gc_mod.collect(s, plan, apply=True)
        self.assertEqual(out["deleted"], 1)
        self.assertFalse(s.has(addr))

    def test_compact_hints(self):
        s = store_mod.PackStore(self.dir)
        addr = s.put(splitter.split_skill("a", BIG).to_dict())
        s.put_text(addr, "hint")
        os.unlink(s.path_for(addr))
        r = gc_mod.compact_hints(s)
        self.assertEqual(r["removed"], 1)

    def test_prune_duplicates_clean(self):
        s = store_mod.PackStore(self.dir)
        s.put(splitter.split_skill("a", BIG).to_dict())
        r = gc_mod.prune_duplicates(s)
        self.assertEqual(r["count"], 0)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
