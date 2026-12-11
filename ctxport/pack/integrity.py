# -*- coding: utf-8 -*-
"""内容寻址与完整性校验。

只做三件事，但这三件事做错任何一件，整个 CAS 都会静默给出错误内容：

1. **地址 = 规范化字节的 SHA-256**。不是指纹的哈希、不是 id 的哈希。
   否则「内容变了但地址没变」，缓存会返回旧内容。
2. **规范化在序列化阶段完成**，写入后就按字节存，读取时不再重新序列化。
   JSON 的 key 顺序、缩进、尾随换行都会影响哈希，必须一次定死。
3. **读时校验**。磁盘会坏、git 会半途中断、用户会手改。读到即验证，
   不匹配就明确报 corruption，绝不「大概能解析就用」。

为什么用两级分片目录：单目录上万文件在某些文件系统上 open 会明显变慢，
分片把目录 entry 数压到 O(sqrt(n))。
"""

from __future__ import annotations

import hashlib
import json
import os
import zlib
from typing import Any, Dict, Optional, Tuple

from ..util import hashing

ALGO = "sha256"
CHUNK = 1 << 20


class Corruption(RuntimeError):
    """内容与地址不匹配，或字节无法解码。"""


# ---------------------------------------------------------------------------
# 规范化序列化
# ---------------------------------------------------------------------------

def canonical_bytes(obj: Any) -> bytes:
    """把对象序列化成「同内容 -> 同字节」的形式。

    三条规定：
      - sort_keys：字典顺序无关
      - ensure_ascii=False：中文按 UTF-8 存，不比 \\uXXXX 长，也更可读
      - 不带尾随换行：多一个 \\n 就换一个哈希
    分隔符用紧凑形式（`,` `:` 不带空格），避免格式化差异污染哈希。
    """
    text = json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return text.encode("utf-8")


def address(data: bytes) -> str:
    """内容 -> 地址（十六进制 SHA-256）。"""
    h = hashlib.new(ALGO)
    view = memoryview(data)
    for i in range(0, len(view), CHUNK):
        h.update(view[i:i + CHUNK])
    return h.hexdigest()


def address_of(obj: Any) -> str:
    return address(canonical_bytes(obj))


def short(addr: str, n: int = 12) -> str:
    return addr[:n]


# ---------------------------------------------------------------------------
# 编解码（带压缩）
# ---------------------------------------------------------------------------

_MAGIC = b"CTXPORT\x01"


def envelope(data: bytes, compress: bool = True) -> bytes:
    """给内容加一个信封：magic + 压缩标志 + 原始长度 + 校验和。

    为什么要信封而不是裸存：
      读的时候能立刻判断「这是不是我们的文件」，以及「是不是被截断了」。
      裸 JSON 被截断时 json.load 的报错是 `Expecting ',' delimiter`，
      完全看不出根因。
    """
    crc = zlib.crc32(data) & 0xFFFFFFFF
    flag = b"\x01" if compress else b"\x00"
    payload = zlib.compress(data, 6) if compress else data
    head = _MAGIC + flag + len(data).to_bytes(8, "big") + crc.to_bytes(4, "big")
    return head + payload


def unwrap(blob: bytes) -> bytes:
    if not blob.startswith(_MAGIC):
        raise Corruption("不是 ctxport 包文件（magic 不匹配）")
    pos = len(_MAGIC)
    if len(blob) < pos + 13:
        raise Corruption("包文件头被截断")
    flag = blob[pos:pos + 1]
    raw_len = int.from_bytes(blob[pos + 1:pos + 9], "big")
    crc = int.from_bytes(blob[pos + 9:pos + 13], "big")
    payload = blob[pos + 13:]
    # zlib 的异常类型不在 Corruption 体系里，必须在这里包一层：
    # 否则调用方 `except Corruption` 捕不到，损坏的文件会把整个装载流程炸掉，
    # 而正确处理方式是「跳过这个包并记录」。
    try:
        data = zlib.decompress(payload) if flag == b"\x01" else payload
    except zlib.error as exc:
        raise Corruption("解压失败（包被截断或损坏）：%s" % exc)
    if len(data) != raw_len:
        raise Corruption("长度不符：头声明 %d，实际 %d" % (raw_len, len(data)))
    if (zlib.crc32(data) & 0xFFFFFFFF) != crc:
        raise Corruption("CRC32 校验失败（内容损坏）")
    return data


def encode_pack(pack: Any, compress: bool = True) -> Tuple[str, bytes]:
    """Pack -> (地址, 落盘字节)。地址基于未压缩的规范字节。"""
    raw = canonical_bytes(pack.to_dict())
    return address(raw), envelope(raw, compress=compress)


def decode_pack(blob: bytes, expect: Optional[str] = None) -> Dict[str, Any]:
    raw = unwrap(blob)
    if expect:
        got = address(raw)
        if got != expect:
            raise Corruption("地址不匹配：期望 %s，实际 %s"
                             % (short(expect), short(got)))
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise Corruption("内容不是合法 UTF-8 JSON: %s" % exc)


# ---------------------------------------------------------------------------
# 增量校验
# ---------------------------------------------------------------------------

def merkle_root(addresses) -> str:
    """一组地址的默克尔根。

    用途：判断「两个工作区的内容集合是否一致」时，比逐个比地址快得多 ——
    只需要比一个值。顺序敏感，所以先排序。
    """
    items = sorted(str(a) for a in addresses)
    return hashing.merkle(items)


def verify_tree(items: Dict[str, str]) -> Dict[str, Any]:
    """给定 {path: expected_address}，检查一致性并给出差异集。

    刻意不读磁盘：把 IO 留在调用方，这里只做纯计算，
    这样能对「两份清单」直接比较，也能单测。
    """
    duplicates: Dict[str, list] = {}
    for path, addr in items.items():
        duplicates.setdefault(addr, []).append(path)
    dup = {a: sorted(ps) for a, ps in duplicates.items() if len(ps) > 1}
    return {
        "count": len(items),
        "unique": len(duplicates),
        "duplicates": dup,
        "root": merkle_root(items.values()),
    }


def diff_manifests(old: Dict[str, str],
                   new: Dict[str, str]) -> Dict[str, list]:
    """两份 {pack_id: fingerprint} 的差异。"""
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    changed = sorted(k for k in set(old) & set(new) if old[k] != new[k])
    return {"added": added, "removed": removed, "changed": changed,
            "unchanged": sorted(k for k in set(old) & set(new)
                                if old[k] == new[k])}


def shard_path(addr: str, depth: int = 2) -> str:
    """地址 -> 相对分片路径，如 `ab/cd/abcdef…`。"""
    if depth <= 0:
        return addr
    seg = 2
    parts = [addr[i * seg:(i + 1) * seg] for i in range(depth)]
    parts.append(addr)
    return os.path.join(*parts)
