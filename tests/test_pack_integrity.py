# -*- coding: utf-8 -*-
"""integrity / store 的单元测试。

重点覆盖「损坏必须被抓住」这一类 —— CAS 最危险的失败模式是
静默返回错误内容，而不是报错。
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from ctxport.pack import integrity as ig
from ctxport.pack import splitter
from ctxport.pack import store as store_mod

SAMPLE = """# T

前言。

## 步骤

1. 做点事
"""


class TestCanonical(unittest.TestCase):
    def test_key_order_invariant(self):
        self.assertEqual(ig.canonical_bytes({"a": 1, "b": 2}),
                         ig.canonical_bytes({"b": 2, "a": 1}))

    def test_no_trailing_newline(self):
        self.assertFalse(ig.canonical_bytes({"a": 1}).endswith(b"\n"))

    def test_utf8_not_escaped(self):
        raw = ig.canonical_bytes({"k": "中文"})
        self.assertIn("中文".encode("utf-8"), raw)
        self.assertNotIn(b"\\u", raw)


class TestEnvelope(unittest.TestCase):
    def test_roundtrip(self):
        data = b"hello world" * 100
        self.assertEqual(ig.unwrap(ig.envelope(data)), data)

    def test_roundtrip_uncompressed(self):
        data = b"xyz"
        self.assertEqual(ig.unwrap(ig.envelope(data, compress=False)), data)

    def test_bad_magic(self):
        with self.assertRaises(ig.Corruption):
            ig.unwrap(b"NOTOURS" + b"\x00" * 40)

    def test_truncated(self):
        blob = ig.envelope(b"a" * 500)
        with self.assertRaises(ig.Corruption):
            ig.unwrap(blob[:20])

    def test_bitflip_detected(self):
        blob = bytearray(ig.envelope(b"payload" * 50))
        blob[-3] ^= 0xFF
        with self.assertRaises(ig.Corruption):
            ig.unwrap(bytes(blob))

    def test_length_mismatch(self):
        blob = bytearray(ig.envelope(b"abc", compress=False))
        # 改长度字段
        blob[len(ig._MAGIC) + 1] = 0xFF
        with self.assertRaises(ig.Corruption):
            ig.unwrap(bytes(blob))


class TestAddress(unittest.TestCase):
    def test_deterministic(self):
        self.assertEqual(ig.address(b"x"), ig.address(b"x"))

    def test_different(self):
        self.assertNotEqual(ig.address(b"x"), ig.address(b"y"))

    def test_large_chunked(self):
        data = b"z" * (3 << 20)
        self.assertEqual(len(ig.address(data)), 64)


class TestMerkle(unittest.TestCase):
    def test_order_insensitive(self):
        self.assertEqual(ig.merkle_root(["a", "b"]), ig.merkle_root(["b", "a"]))

    def test_content_sensitive(self):
        self.assertNotEqual(ig.merkle_root(["a"]), ig.merkle_root(["a", "b"]))


class TestDiff(unittest.TestCase):
    def test_added_removed_changed(self):
        d = ig.diff_manifests({"a": "1", "b": "1", "c": "1"},
                              {"b": "2", "c": "1", "d": "1"})
        self.assertEqual(d["added"], ["d"])
        self.assertEqual(d["removed"], ["a"])
        self.assertEqual(d["changed"], ["b"])
        self.assertEqual(d["unchanged"], ["c"])


class TestVerifyTree(unittest.TestCase):
    def test_duplicates(self):
        r = ig.verify_tree({"a": "h1", "b": "h1", "c": "h2"})
        self.assertEqual(r["count"], 3)
        self.assertEqual(r["unique"], 2)
        self.assertIn("h1", r["duplicates"])


class TestShardPath(unittest.TestCase):
    def test_shape(self):
        p = ig.shard_path("abcdef1234", 2)
        self.assertTrue(p.endswith("abcdef1234"))
        self.assertIn("ab", p)


class TestStore(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="ctxport-store-")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _pack(self):
        return splitter.split_skill("t", SAMPLE)

    def test_put_get(self):
        s = store_mod.PackStore(self.dir)
        addr = s.put(self._pack().to_dict())
        self.assertTrue(s.has(addr))
        self.assertEqual(s.get(addr)["pack_id"], "t")

    def test_put_idempotent(self):
        s = store_mod.PackStore(self.dir)
        a1 = s.put(self._pack().to_dict())
        a2 = s.put(self._pack().to_dict())
        self.assertEqual(a1, a2)
        self.assertEqual(len(s.addresses()), 1)

    def test_content_addressed(self):
        s = store_mod.PackStore(self.dir)
        a1 = s.put(self._pack().to_dict())
        changed = self._pack().to_dict()
        changed["fragments"][0]["body"] += "补充"
        a2 = s.put(changed)
        self.assertNotEqual(a1, a2)

    def test_missing_raises(self):
        s = store_mod.PackStore(self.dir)
        with self.assertRaises(store_mod.StoreError):
            s.get("0" * 64)

    def test_corruption_detected(self):
        s = store_mod.PackStore(self.dir)
        addr = s.put(self._pack().to_dict())
        path = s.path_for(addr)
        blob = bytearray(open(path, "rb").read())
        blob[-4] ^= 0xFF
        with open(path, "wb") as f:
            f.write(bytes(blob))
        with self.assertRaises(ig.Corruption):
            s.get(addr)

    def test_verify_all(self):
        s = store_mod.PackStore(self.dir)
        s.put(self._pack().to_dict())
        r = s.verify_all()
        self.assertEqual(r["checked"], 1)
        self.assertEqual(r["corrupt"], [])

    def test_stat(self):
        s = store_mod.PackStore(self.dir)
        s.put(self._pack().to_dict())
        st = s.stat()
        self.assertEqual(st["packs"], 1)
        self.assertGreater(st["bytes"], 0)

    def test_delete(self):
        s = store_mod.PackStore(self.dir)
        addr = s.put(self._pack().to_dict())
        self.assertTrue(s.delete(addr))
        self.assertFalse(s.has(addr))

    def test_hint(self):
        s = store_mod.PackStore(self.dir)
        addr = s.put(self._pack().to_dict())
        s.put_text(addr, "标记")
        self.assertEqual(s.hint(addr), "标记")

    def test_no_tmp_left(self):
        s = store_mod.PackStore(self.dir)
        s.put(self._pack().to_dict())
        for _dirpath, _d, files in os.walk(self.dir):
            for f in files:
                self.assertFalse(f.endswith(".tmp"), f)

    def test_put_bytes(self):
        s = store_mod.PackStore(self.dir)
        addr = s.put_bytes(b"raw bytes")
        self.assertEqual(s.get_bytes(addr), b"raw bytes")

    def test_put_bytes_verify_mismatch(self):
        s = store_mod.PackStore(self.dir)
        addr = s.put_bytes(b"raw")
        path = s.path_for(addr)
        blob = bytearray(open(path, "rb").read())
        blob[-4] ^= 0xFF
        with open(path, "wb") as f:
            f.write(bytes(blob))
        with self.assertRaises(ig.Corruption):
            s.get_bytes(addr)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
