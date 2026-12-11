"""发现层测试：扫描、忽略规则、显式清单、Workspace 组装。"""

from __future__ import annotations

import os
import unittest

from ctxport.discovery import manifest, scanner, workspace
from ctxport.util import paths

from tests.helpers import TempWorkspace


class TestScan(unittest.TestCase):
    def test_finds_three_kinds(self):
        with TempWorkspace() as ws:
            ws.agents("AGENTS.md")
            ws.skill("deploy")
            ws.tools("specs/mcp.json")
            res = scanner.scan(ws.root)
            self.assertEqual([f.rel for f in res.agents], ["AGENTS.md"])
            self.assertEqual([f.rel for f in res.skills],
                             ["skills/deploy/SKILL.md"])
            self.assertEqual([f.rel for f in res.tools], ["specs/mcp.json"])

    def test_ignore_dirs(self):
        with TempWorkspace() as ws:
            ws.skill("a")
            ws.write("node_modules/x/SKILL.md", "---\nname: x\n---\n")
            res = scanner.scan(ws.root, ignore_dirs=["node_modules"])
            self.assertEqual(len(res.skills), 1)

    def test_ignore_globs(self):
        with TempWorkspace() as ws:
            ws.skill("a")
            ws.skill("b")
            res = scanner.scan(ws.root, ignore_globs=["skills/b/**"])
            self.assertEqual(len(res.skills), 1)

    def test_gitignore_respected(self):
        with TempWorkspace() as ws:
            ws.skill("keep")
            ws.write(".gitignore", "vendor/\n")
            ws.write("vendor/SKILL.md", "---\nname: v\n---\n")
            res = scanner.scan(ws.root, respect_gitignore=True)
            self.assertEqual(len(res.skills), 1)
            res_all = scanner.scan(ws.root, respect_gitignore=False)
            self.assertEqual(len(res_all.skills), 2)

    def test_deterministic_order(self):
        with TempWorkspace() as ws:
            for sid in ("c", "a", "b"):
                ws.skill(sid)
            one = [f.rel for f in scanner.scan(ws.root).skills]
            two = [f.rel for f in scanner.scan(ws.root).skills]
            self.assertEqual(one, two)
            self.assertEqual(one, sorted(one))

    def test_depth_limit(self):
        with TempWorkspace() as ws:
            ws.write("a/b/c/d/e/SKILL.md", "---\nname: deep\n---\n")
            res = scanner.scan(ws.root, max_depth=2)
            self.assertEqual(res.skills, [])

    def test_rel_paths_posix(self):
        with TempWorkspace() as ws:
            ws.skill("a")
            rel = scanner.scan(ws.root).skills[0].rel
            self.assertNotIn("\\", rel)


class TestManifest(unittest.TestCase):
    def test_absent_is_empty(self):
        with TempWorkspace() as ws:
            m = manifest.load(ws.root)
            self.assertEqual(m.skills, {})

    def test_load_object_form(self):
        with TempWorkspace() as ws:
            ws.write("ctxport.manifest.json",
                     '{"skills": {"a": {"tags": ["ops"]}},'
                     ' "capabilities": {"cap": ["a"]}}')
            m = manifest.load(ws.root)
            self.assertEqual(m.tag_of("a"), ["ops"])
            self.assertEqual(m.capabilities["cap"], ["a"])

    def test_load_array_form(self):
        with TempWorkspace() as ws:
            ws.write("ctxport.manifest.json",
                     '{"skills": [{"id": "a", "disabled": true}]}')
            m = manifest.load(ws.root)
            self.assertIn("a", manifest.exclude_set(m))

    def test_unknown_key_raises(self):
        with TempWorkspace() as ws:
            ws.write("ctxport.manifest.json", '{"bogus": 1}')
            with self.assertRaises(Exception):
                manifest.load(ws.root)


class TestWorkspaceBuild(unittest.TestCase):
    def test_basic(self):
        with TempWorkspace() as ws:
            ws.agents()
            ws.skill("deploy")
            ws.tools()
            built = workspace.build(ws.root)
            self.assertEqual(len(built.agents), 1)
            self.assertEqual(len(built.skills), 1)
            self.assertEqual(len(built.tools), 1)
            self.assertTrue(built.fingerprint)

    def test_duplicate_skill_id_records_error(self):
        with TempWorkspace() as ws:
            ws.write("a/SKILL.md", "---\nname: dup\n---\n")
            ws.write("b/SKILL.md", "---\nname: dup\n---\n")
            built = workspace.build(ws.root)
            self.assertEqual(len(built.skills), 1)
            self.assertTrue(any("重复" in e for e in built.errors))

    def test_broken_frontmatter_records_error(self):
        with TempWorkspace() as ws:
            ws.write("x/SKILL.md", "---\nname: a\nno close\n")
            built = workspace.build(ws.root)
            self.assertTrue(built.errors)

    def test_skill_priority_sort(self):
        # 约定：priority 数值小 = 优先级高（和 nice 值一致），
        # 所以 workspace 里按 priority **升序**排，high(10) 在前。
        with TempWorkspace() as ws:
            ws.skill("low", priority=90)
            ws.skill("high", priority=10)
            built = workspace.build(ws.root)
            self.assertEqual([s.id for s in built.skills], ["high", "low"])

    def test_provides(self):
        with TempWorkspace() as ws:
            ws.skill("a")  # 无 provides
            built = workspace.build(ws.root)
            self.assertEqual(built.provided_capabilities(), {})

    def test_fingerprint_changes_with_content(self):
        with TempWorkspace() as ws:
            ws.skill("a")
            f1 = workspace.build(ws.root).fingerprint
            ws.skill("a", desc="改过的描述")
            f2 = workspace.build(ws.root).fingerprint
            self.assertNotEqual(f1, f2)

    def test_missing_root_raises(self):
        with self.assertRaises(Exception):
            workspace.build("/nonexistent/ctxport-root")


if __name__ == "__main__":
    unittest.main()
