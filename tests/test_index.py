"""索引层测试：依赖图、能力门控、触发匹配、装载规划。"""

from __future__ import annotations

import unittest

from ctxport.errors import ConfigRefError, CycleDetected
from ctxport.index import capability, dependency, planner, trigger
from ctxport.parser import skillmd


def _skill(sid, priority=50, deps=None, triggers=None, always=False,
           conflicts=None, caps=None, tools=None):
    fm = ["---", "name: %s" % sid, "description: 描述 %s" % sid,
          "priority: %d" % priority]
    if deps:
        fm.append("dependencies: [%s]" % ", ".join(deps))
    if triggers:
        fm.append("triggers: [%s]" % ", ".join(triggers))
    if always:
        fm.append("always_apply: true")
    if conflicts:
        fm.append("conflicts: [%s]" % ", ".join(conflicts))
    if caps:
        fm.append("requires_capabilities: [%s]" % ", ".join(caps))
    if tools:
        fm.append("requires_tools: [%s]" % ", ".join(tools))
    fm.append("---")
    fm.append("## 步骤")
    fm.append("1. 做点事")
    return skillmd.parse("\n".join(fm) + "\n", "skills/%s/SKILL.md" % sid)


CFG = {
    "skills": {"mode": "index", "max_index_entries": 40,
               "dependency_depth": 2, "trigger_match": "keyword",
               "auto_include": ["always_apply"]},
    "capabilities": {"unknown_policy": "warn"},
}


class TestDependency(unittest.TestCase):
    def test_topological(self):
        g = dependency.build({"a": ["b"], "b": ["c"], "c": []},
                             known=["a", "b", "c"])
        self.assertEqual(dependency.topo_order(g), ["c", "b", "a"])

    def test_build_order_root_first(self):
        # 装载顺序不是 topo：根在前，根内部先递归依赖
        g = dependency.build({"deploy": ["test"], "test": [],
                              "zzz": []},
                             known=["deploy", "test", "zzz"])
        self.assertEqual(dependency.build_order(g, ["deploy"]),
                         ["test", "deploy"])

    def test_cycle_detected(self):
        g = dependency.build({"a": ["b"], "b": ["a"]}, known=["a", "b"])
        self.assertIsNotNone(dependency.detect_cycle(g))

    def test_no_cycle(self):
        g = dependency.build({"a": ["b"], "b": []}, known=["a", "b"])
        self.assertIsNone(dependency.detect_cycle(g))

    def test_topo_raises_on_cycle(self):
        g = dependency.build({"a": ["b"], "b": ["a"]}, known=["a", "b"])
        with self.assertRaises(CycleDetected):
            dependency.topo_order(g)

    def test_closure_depth(self):
        g = dependency.build({"a": ["b"], "b": ["c"], "c": ["d"]},
                             known=["a", "b", "c", "d"])
        self.assertEqual(dependency.closure(g, ["a"], 1),
                         {"a": 0, "b": 1})
        self.assertEqual(dependency.closure(g, ["a"], 3),
                         {"a": 0, "b": 1, "c": 2, "d": 3})

    def test_closure_zero_depth(self):
        g = dependency.build({"a": ["b"]}, known=["a", "b"])
        self.assertEqual(dependency.closure(g, ["a"], 0), {"a": 0})

    def test_missing_dependency(self):
        g = dependency.build({"a": ["ghost"]}, known=["a"],
                             allow_external=True)
        self.assertEqual(dependency.missing_dependencies(g, ["a"]),
                         [("a", "ghost")])

    def test_scc(self):
        g = dependency.build({"a": ["b"], "b": ["c"], "c": ["a"], "d": []},
                             known=["a", "b", "c", "d"])
        comps = dependency.strongly_connected(g)
        self.assertEqual(len(comps), 1)
        self.assertEqual(comps[0], ["a", "b", "c"])

    def test_reverse_closure(self):
        g = dependency.build({"a": ["c"], "b": ["c"]}, known=["a", "b", "c"])
        got = dependency.reverse_closure(g, ["c"], 1)
        self.assertEqual(set(got), {"a", "b", "c"})


class TestCapability(unittest.TestCase):
    def test_ok_when_provided(self):
        blocked, degraded = capability.evaluate(
            "s", ["cap"], [], {"cap"}, set(), "warn")
        self.assertEqual((blocked, degraded), ([], []))

    def test_warn_policy_degrades(self):
        blocked, degraded = capability.evaluate(
            "s", ["cap"], [], set(), set(), "warn")
        self.assertEqual(blocked, [])
        self.assertEqual(len(degraded), 1)

    def test_error_policy_blocks(self):
        blocked, _ = capability.evaluate(
            "s", ["cap"], [], set(), set(), "error")
        self.assertTrue(blocked)

    def test_missing_tool(self):
        blocked, degraded = capability.evaluate(
            "s", [], ["t"], set(), set(), "error")
        self.assertTrue(blocked)

    def test_matrix_status(self):
        rows = capability.matrix({"a": ["s1"]}, {"a": ["s2"], "b": ["s3"]})
        by_cap = {r["capability"]: r for r in rows}
        self.assertEqual(by_cap["a"]["status"], "ok")
        self.assertEqual(by_cap["b"]["status"], "missing")

    def test_gate_aggregates(self):
        s = _skill("x", caps=["missing_cap"])
        res = capability.gate([s], set(), set(), "error")
        self.assertFalse(res.ok)
        self.assertEqual(len(res.blocked), 1)

    def test_declared_but_unused(self):
        s = _skill("x", caps=["a"])
        self.assertEqual(capability.declared_but_unused({"a", "b"}, [s]), ["b"])


class TestTrigger(unittest.TestCase):
    def test_word_boundary_prevents_false_positive(self):
        self.assertFalse(trigger.contains_word("the latest build", "test"))
        self.assertTrue(trigger.contains_word("run the test", "test"))

    def test_cjk_match(self):
        self.assertTrue(trigger.contains_word("帮我部署一下", "部署"))
        self.assertFalse(trigger.contains_word("帮我", "帮"))

    def test_fuzzy(self):
        self.assertLessEqual(trigger.edit_distance("deploy", "deply"), 1)

    def test_score_order(self):
        s, hits = trigger.score("please deploy now", ["deploy"], ["now"])
        self.assertGreater(s, 0)
        self.assertIn("deploy", hits)

    def test_match_all_sorted(self):
        cands = [("a", ["deploy"], []), ("b", ["deploy", "now"], ["now"])]
        got = trigger.match_all("deploy now", cands)
        self.assertEqual(got[0][0], "b")

    def test_expand_query(self):
        words = trigger.expand_query("把 ctxport 的 deploy 做完")
        self.assertIn("ctxport", words)
        self.assertIn("deploy", words)


class TestPlanner(unittest.TestCase):
    def test_always_apply_included(self):
        skills = [_skill("a", always=True), _skill("b")]
        sel = planner.plan(skills, CFG, query="")
        self.assertIn("a", sel.order)
        self.assertNotIn("b", sel.order)

    def test_trigger_selects(self):
        skills = [_skill("deploy", triggers=["部署"]), _skill("other")]
        sel = planner.plan(skills, CFG, query="帮我部署一下")
        self.assertIn("deploy", sel.order)

    def test_dependency_pulled_in(self):
        skills = [_skill("deploy", triggers=["部署"], deps=["test-run"]),
                  _skill("test-run")]
        sel = planner.plan(skills, CFG, query="部署")
        self.assertIn("test-run", sel.order)

    def test_dependency_depth_limit(self):
        skills = [_skill("a", triggers=["x"], deps=["b"]),
                  _skill("b", deps=["c"]), _skill("c", deps=["d"]),
                  _skill("d")]
        cfg = dict(CFG)
        cfg["skills"] = dict(CFG["skills"], dependency_depth=1)
        sel = planner.plan(skills, cfg, query="x")
        self.assertIn("b", sel.order)
        self.assertNotIn("d", sel.order)

    def test_priority_below_ten_is_mandatory(self):
        skills = [_skill("safety", priority=1)]
        sel = planner.plan(skills, CFG, query="")
        self.assertIn("safety", sel.order)

    def test_conflict_drops_lower_score(self):
        skills = [_skill("a", triggers=["deploy"], conflicts=["b"]),
                  _skill("b")]
        sel = planner.plan(skills, CFG, query="deploy")
        self.assertIn("a", sel.order)
        self.assertNotIn("b", sel.order)
        self.assertTrue(sel.conflicts)

    def test_cycle_raises(self):
        skills = [_skill("a", deps=["b"], always=True),
                  _skill("b", deps=["a"])]
        with self.assertRaises(CycleDetected):
            planner.plan(skills, CFG, query="")

    def test_unknown_forced_raises(self):
        with self.assertRaises(ConfigRefError):
            planner.plan([_skill("a")], CFG, forced=["ghost"])

    def test_exclude(self):
        skills = [_skill("a", always=True)]
        sel = planner.plan(skills, CFG, excluded=["a"])
        self.assertNotIn("a", sel.order)

    def test_full_mode(self):
        cfg = dict(CFG)
        cfg["skills"] = dict(CFG["skills"], mode="full")
        skills = [_skill("a"), _skill("b")]
        sel = planner.plan(skills, cfg, query="")
        self.assertEqual(set(sel.order), {"a", "b"})

    def test_none_mode(self):
        cfg = dict(CFG)
        cfg["skills"] = dict(CFG["skills"], mode="none")
        sel = planner.plan([_skill("a", always=True)], cfg)
        self.assertEqual(sel.order, [])

    def test_limit_truncates_with_note(self):
        cfg = dict(CFG)
        cfg["skills"] = dict(CFG["skills"], max_index_entries=2)
        skills = [_skill("s%d" % i, always=True) for i in range(5)]
        sel = planner.plan(skills, cfg)
        self.assertEqual(len(sel.order), 2)
        self.assertTrue(any(c.get("note") for c in sel.conflicts))

    def test_deterministic_order(self):
        skills = [_skill("a", always=True), _skill("b", always=True)]
        one = planner.plan(skills, CFG).order
        two = planner.plan(list(reversed(skills)), CFG).order
        self.assertEqual(one, two)

    def test_explain_text(self):
        sel = planner.plan([_skill("a", always=True)], CFG)
        self.assertTrue(planner.explain(sel))


if __name__ == "__main__":
    unittest.main()
