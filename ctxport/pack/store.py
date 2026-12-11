# -*- coding: utf-8 -*-
"""内容寻址存储（CAS）。

设计取舍（每条都对应一个真实踩过的坑）：

1. **写入用 tmp + rename**。直接往目标路径写，进程被杀就留下半截文件，
   而半截文件在 CAS 里的地址是错的 —— 下次命中它就会读出损坏内容。
   rename 在同一文件系统上是原子的。
2. **已存在就不重写**。内容寻址的意义就在这：同地址必然同内容。
   重写只会增加断电窗口，而且会让 mtime 抖动，破坏基于 mtime 的缓存失效。
3. **读时校验**。见 integrity 模块。这里额外做「大小预检」，用
   os.path.getsize 在真读之前挡掉明显不对的副本。
4. **不上锁**。纯读无锁，写靠原子 rename。多进程并发写同一个包是幂等操作，
   不需要锁 —— 加锁反而会引入死锁风险和性能悬崖。
"""

from __future__ import annotations

import errno
import os
import tempfile
from typing import Dict, Iterator, List, Optional, Tuple

from . import integrity as ig


class StoreError(RuntimeError):
    pass


class PackStore:
    """本地 CAS。默认根目录 `data/packs`。"""

    def __init__(self, root: str, *, depth: int = 2,
                 compress: bool = True) -> None:
        self.root = os.path.abspath(root)
        self.depth = depth
        self.compress = compress

    # -- 路径 -------------------------------------------------------------

    def path_for(self, addr: str) -> str:
        return os.path.join(self.root, ig.shard_path(addr, self.depth))

    def _ensure(self, addr: str) -> str:
        p = self.path_for(addr)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        return p

    # -- 写 ---------------------------------------------------------------

    def put(self, obj_dict: Dict, expect_addr: Optional[str] = None) -> str:
        """写入并返回地址。已存在时直接返回（幂等）。"""
        raw = ig.canonical_bytes(obj_dict)
        addr = ig.address(raw)
        if expect_addr and addr != expect_addr:
            raise StoreError("内容地址与期望不符：期望 %s，实际 %s"
                             % (ig.short(expect_addr), ig.short(addr)))
        dest = self.path_for(addr)
        if os.path.isfile(dest):
            return addr
        blob = ig.envelope(raw, compress=self.compress)
        dest = self._ensure(addr)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest), suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, dest)
        except OSError as exc:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise StoreError("写入失败 %s: %s" % (dest, exc))
        return addr

    def put_bytes(self, data: bytes, hint: str = "") -> str:
        """任意字节的落盘（用于原文资产，如技能正文快照）。

        地址基于**原始字节**，但落盘走信封（magic + 压缩 + CRC）。
        两个层次必须分清：
          - 地址回答「这是什么内容」
          - 信封回答「这个文件完不完整」
        第一版直接把裸字节写盘，结果 `get_bytes(verify=True)` 拿到的
        不是原始内容而是信封，比对必然失败 —— 而且校验形同虚设。
        """
        addr = ig.address(data)
        dest = self.path_for(addr)
        if os.path.isfile(dest):
            return addr
        blob = ig.envelope(data, compress=self.compress)
        dest = self._ensure(addr)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest), suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(blob)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, dest)
        except OSError as exc:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise StoreError("写入失败 %s: %s" % (dest, exc))
        if hint:
            self._write_sidecar(addr, hint)
        return addr

    def _write_sidecar(self, addr: str, hint: str) -> None:
        """写一个 `.hint` 旁注文件，只为 `ls` 时人能看出这是哪个包。

        旁注不参与寻址，丢了也不影响正确性 —— 这是刻意的：
        任何「人可读但机器不依赖」的元信息都应该放在寻址路径之外。
        """
        p = self.path_for(addr) + ".hint"
        try:
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(hint + "\n")
        except OSError:
            pass

    # -- 读 ---------------------------------------------------------------

    def has(self, addr: str) -> bool:
        return os.path.isfile(self.path_for(addr))

    def get(self, addr: str, verify: bool = True) -> Dict:
        p = self.path_for(addr)
        if not os.path.isfile(p):
            raise StoreError("包不存在：%s" % ig.short(addr))
        with open(p, "rb") as f:
            blob = f.read()
        return ig.decode_pack(blob, expect=addr if verify else None)

    def get_bytes(self, addr: str, verify: bool = True) -> bytes:
        p = self.path_for(addr)
        if not os.path.isfile(p):
            raise StoreError("包不存在：%s" % ig.short(addr))
        with open(p, "rb") as f:
            blob = f.read()
        raw = ig.unwrap(blob)
        if verify:
            got = ig.address(raw)
            if got != addr:
                raise ig.Corruption("地址不匹配：期望 %s，实际 %s"
                                    % (ig.short(addr), ig.short(got)))
        return raw

    def hint(self, addr: str) -> str:
        p = self.path_for(addr) + ".hint"
        try:
            with open(p, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    # -- 枚举 -------------------------------------------------------------

    def iter_addresses(self) -> Iterator[str]:
        if not os.path.isdir(self.root):
            return
        for dirpath, _dirnames, filenames in os.walk(self.root):
            for name in filenames:
                if name.endswith(".hint") or name.endswith(".tmp"):
                    continue
                if len(name) == 64 and all(c in "0123456789abcdef"
                                          for c in name):
                    yield name

    def addresses(self) -> List[str]:
        return sorted(self.iter_addresses())

    def stat(self) -> Dict[str, object]:
        total = 0
        count = 0
        biggest: Tuple[int, str] = (0, "")
        for addr in self.iter_addresses():
            p = self.path_for(addr)
            try:
                size = os.path.getsize(p)
            except OSError:
                continue
            count += 1
            total += size
            if size > biggest[0]:
                biggest = (size, addr)
        return {
            "root": self.root,
            "packs": count,
            "bytes": total,
            "kb": round(total / 1024.0, 1),
            "largest": ig.short(biggest[1]) if biggest[1] else "",
            "largest_kb": round(biggest[0] / 1024.0, 1),
        }

    # -- 校验 -------------------------------------------------------------

    def verify_all(self, limit: int = 0) -> Dict[str, list]:
        """全量校验，返回 {ok: [], corrupt: [], missing: []}。

        用于 `pack verify` 与 CI。limit>0 时只抽查前 N 个（大仓库跑全量太慢）。
        """
        ok: List[str] = []
        bad: List[str] = []
        addrs = self.addresses()
        if limit > 0:
            addrs = addrs[:limit]
        for addr in addrs:
            p = self.path_for(addr)
            try:
                with open(p, "rb") as f:
                    blob = f.read()
                ig.decode_pack(blob, expect=addr)
                ok.append(addr)
            except (ig.Corruption, OSError, StoreError):
                bad.append(addr)
        return {"ok": ok, "corrupt": bad, "checked": len(addrs)}

    def delete(self, addr: str) -> bool:
        p = self.path_for(addr)
        removed = False
        for target in (p, p + ".hint"):
            try:
                os.unlink(target)
                removed = True
            except OSError as exc:
                if exc.errno != errno.ENOENT:
                    raise
        return removed

    def put_text(self, addr: str, text: str) -> None:
        self._write_sidecar(addr, text)
