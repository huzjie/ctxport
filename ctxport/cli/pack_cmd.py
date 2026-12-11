# -*- coding: utf-8 -*-
"""`ctxport pack` 子命令：上下文包的构建、装载、诊断与回收。

命令清单（每个都对应一个真实使用场景，不做「为凑数」的命令）：

    pack build     把工作区技能切分成包并写入 CAS + 清单
    pack list      列出包里有什么、多大、must 占比多少
    pack show      看一个包的全部片段与正文
    pack load      按预算装载一个包，直接打印可粘贴的上下文
    pack explain   为什么这段装了、那段没装（逐片段给原因）
    pack doctor    清单/CAS/引用的全量体检
    pack graph     跨包引用图：拓扑序、悬空边、环
    pack savings   懒装载收益估算（索引态 / 全文态 / 按需）
    pack gc        回收不可达对象（默认 dry-run）
    pack verify    校验 CAS 全部对象完整性

约定：所有命令默认只读。唯一会写盘的是 build 与 gc --apply。
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

from ctxport.cli import ui
from ctxport.discovery import workspace as ws_mod
from ctxport.pack import gc as gc_mod
from ctxport.pack import integrity as ig
from ctxport.pack import linker, metrics, resolver, splitter
from ctxport.pack import loader as loader_mod
from ctxport.pack import manifest as mf
from ctxport.pack.model import KIND_MUST, WorkspaceManifest
from ctxport.pack.store import PackStore, StoreError
from ctxport.util import jsonx, paths, tokencount

PACK_DIR = "data/packs"


# ---------------------------------------------------------------------------
# 公共
# ---------------------------------------------------------------------------

def _store(args: Any) -> PackStore:
    root = getattr(args, "pack_dir", None) or os.path.join(args.root, PACK_DIR)
    return PackStore(root)


def _manifest(args: Any) -> mf.ManifestFile:
    root = getattr(args, "manifest_dir", None) or os.path.join(
        args.root, "data")
    return mf.ManifestFile(root)


def _build_packs(args: Any) -> List[Any]:
    """从工作区技能构建全部包（不落盘）。"""
    ws = ws_mod.build(args.root)
    packs = []
    for s in ws.skills:
        try:
            packs.append(splitter.split_skill(
                s.id, s.body,
                meta={"aliases": list(s.meta.get("aliases") or []),
                      "source": s.rel_path}))
        except Exception as exc:                    # noqa: BLE001
            print(ui.warn("跳过技能 %s：%s" % (s.id, exc)))
    return packs


def _resolve_name(args: Any, packs: Dict[str, Any], name: str) -> str:
    table = resolver.AliasTable().from_packs(packs.values())
    return table.resolve(name)


def _emit(payload: Any, as_json: bool) -> None:
    if as_json:
        print(jsonx.dumps_stable(payload))


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------

def build_cmd(args: Any) -> int:
    packs = _build_packs(args)
    if not packs:
        print(ui.err("工作区里没有任何技能，无法构建包"))
        return 3

    store = _store(args)
    mfile = _manifest(args)
    old = mfile.load()
    new = WorkspaceManifest()

    for p in packs:
        problems = splitter.rebalance(p).validate() if args.rebalance else \
            p.validate()
        if problems:
            for msg in problems:
                print(ui.err("包 %s 不合法：%s" % (p.pack_id, msg)))
            return 4
        addr = store.put(p.to_dict())
        # shard 用内容地址的前 4 位（两级 * 2 位），且固定正斜杠。
        # 不能拿 pack.fingerprint 算：指纹不含 meta、且会随 rebalance 变，
        # 而分片目录必须和 CAS 实际存放位置一致，否则 gc 找不到对象。
        new.put(p, shard="%s/%s" % (addr[:2], addr[2:4]))
        # 清单里记 addr，回收时才知道哪些对象可达。
        # 只记指纹会导致 CAS 对象无法从清单反查 —— 回收会把它们全判成不可达。
        new.entries[p.pack_id]["addr"] = addr
        store.put_text(addr, "%s · %s" % (p.pack_id, p.skill))

    diff = mf.diff(old, new)
    if not args.dry_run:
        mfile.save(new, build_id=ig.merkle_root(
            e.get("addr", "") for e in new.entries.values()))

    if not args.json:
        print(ui.ok("%s 构建完成：%d 个包 · %d tokens · %d 片段"
                    % (ui.sym("ok"), len(packs),
                       sum(p.tokens for p in packs),
                       sum(len(p.fragments) for p in packs))))
        print(ui.dim("   新增 %d · 变更 %d · 移除 %d%s"
                     % (len(diff["added"]), len(diff["changed"]),
                        len(diff["removed"]),
                        "（dry-run 未写盘）" if args.dry_run else "")))
        for row in sorted(packs, key=lambda p: -p.tokens)[:10]:
            print("   %-28s %6d tokens  %2d 片段  must %.0f%%"
                  % (row.pack_id, row.tokens, len(row.fragments),
                     metrics.must_ratio(row) * 100))
    _emit({"packs": len(packs), "diff": diff,
           "entries": {k: v for k, v in new.entries.items()}}, args.json)
    return 0


# ---------------------------------------------------------------------------
# list / show
# ---------------------------------------------------------------------------

def list_cmd(args: Any) -> int:
    m = _manifest(args).load()
    if not len(m):
        print(ui.warn("清单为空，先跑 `ctxport pack build`"))
        return 3
    rows = sorted(m.entries.items(),
                  key=lambda kv: -int(kv[1].get("tokens", 0)))
    if not args.json:
        print(ui.dim("%-32s %8s %6s  %s" % ("PACK", "TOKENS", "FRAGS",
                                            "FINGERPRINT")))
        for pid, e in rows:
            print("%-32s %8s %6s  %s"
                  % (pid, e.get("tokens", 0), e.get("fragments", 0),
                     str(e.get("fingerprint", ""))[:12]))
        print(ui.dim("共 %d 个包 · %d tokens"
                     % (len(rows), sum(int(e.get("tokens", 0))
                                       for _p, e in rows))))
    _emit(mf.summarize(m.entries), args.json)
    return 0


def show_cmd(args: Any) -> int:
    packs = {p.pack_id: p for p in _build_packs(args)}
    try:
        pid = _resolve_name(args, packs, args.name)
    except resolver.AliasError as exc:
        print(ui.err(str(exc)))
        return 3
    p = packs[pid]
    if args.json:
        print(jsonx.dumps_stable(p.to_dict()))
        return 0
    print(ui.bold("包 %s" % p.pack_id) if hasattr(ui, "bold")
          else "包 %s" % p.pack_id)
    print(ui.dim("  入口 %s · %d 片段 · %d tokens · must %.0f%% · 指纹 %s"
                 % (p.entry, len(p.fragments), p.tokens,
                    metrics.must_ratio(p) * 100, p.fingerprint[:12])))
    for f in p.ordered:
        print("  [%s] %-28s %5d t  %s"
              % (f.kind, f.fid, f.tokens, f.heading))
    if args.body:
        print()
        for f in p.ordered:
            print(ui.dim("── %s ──" % f.fid))
            print(f.body)
    return 0


# ---------------------------------------------------------------------------
# load
# ---------------------------------------------------------------------------

def load_cmd(args: Any) -> int:
    packs = {p.pack_id: p for p in _build_packs(args)}
    try:
        pid = _resolve_name(args, packs, args.name)
    except resolver.AliasError as exc:
        print(ui.err(str(exc)))
        return 3

    ld = loader_mod.Loader(packs=packs)
    frags = [s.strip() for s in (args.fragment or "").split(",")
             if s.strip()] or None
    try:
        res = ld.load(pid, budget=args.budget, fragments=frags,
                      expand_refs=not args.no_expand,
                      depth=args.depth,
                      per_pack_budget=args.per_pack_budget)
    except StoreError as exc:
        print(ui.err(str(exc)))
        return 4

    if args.json:
        print(jsonx.dumps_stable(res.to_dict()))
        return 0
    if args.meta:
        print(ui.dim("> %d tokens / 预算 %s%s"
                     % (res.tokens, res.budget,
                        " · 已降级" if res.degraded else "")))
    print(loader_mod.Loader.render(res))
    return 0


# ---------------------------------------------------------------------------
# explain
# ---------------------------------------------------------------------------

def explain_cmd(args: Any) -> int:
    packs = {p.pack_id: p for p in _build_packs(args)}
    try:
        pid = _resolve_name(args, packs, args.name)
    except resolver.AliasError as exc:
        print(ui.err(str(exc)))
        return 3
    p = packs[pid]
    ld = loader_mod.Loader(packs=packs)
    res = ld.load(pid, budget=args.budget)
    loaded = {f.fid: f for f in res.fragments}

    rows: List[Dict[str, object]] = []
    used = 0
    for f in p.ordered:
        got = loaded.get(f.fid)
        if got is None:
            reason = "预算不足且无降级空间"
        elif got.mode == loader_mod.RENDER_MODE_FULL:
            reason = "必须片段（无条件装载）" if f.kind == KIND_MUST \
                else "预算充足，全文装载"
        elif got.mode == loader_mod.RENDER_MODE_HEAD:
            reason = "预算不足，降级为标题（省 %d tokens）" % (
                f.tokens - got.tokens)
        else:
            reason = "跳过"
        if got:
            used += got.tokens
        rows.append({"id": f.fid, "kind": f.kind, "tokens": f.tokens,
                     "loaded_tokens": got.tokens if got else 0,
                     "mode": got.mode if got else "skip", "reason": reason})

    if not args.json:
        print(ui.dim("包 %s · 预算 %d · 实际 %d tokens"
                     % (pid, res.budget, res.tokens)))
        for r in rows:
            mark = {"full": "✓", "head": "~", "skip": "✗"}.get(
                str(r["mode"]), "?")
            print("  %s %-28s %5d→%-5d %s"
                  % (mark, r["id"], r["tokens"], r["loaded_tokens"],
                     r["reason"]))
        for note in res.notes:
            print(ui.dim("  · " + note))
        if res.dropped:
            print(ui.warn("  未装载：%s" % "、".join(res.dropped)))
    _emit({"pack": pid, "budget": res.budget, "tokens": res.tokens,
           "rows": rows, "notes": res.notes,
           "dropped": res.dropped}, args.json)
    return 0


# ---------------------------------------------------------------------------
# doctor
# ---------------------------------------------------------------------------

def doctor_cmd(args: Any) -> int:
    packs = _build_packs(args)
    if getattr(args, "rebalance", False):
        for p in packs:
            splitter.rebalance(p)
    packs = {p.pack_id: p for p in packs}
    mfile = _manifest(args)
    m = mfile.load()
    store = _store(args)
    checks: List[Dict[str, object]] = []

    def add(name: str, ok: bool, detail: str, level: str = "") -> None:
        lvl = level or ("OK" if ok else "FAIL")
        checks.append({"name": name, "ok": ok, "level": lvl,
                       "detail": detail})

    add("manifest", len(m) > 0,
        "清单 %d 个包" % len(m) if len(m) else "清单为空，先跑 pack build")
    problems = mf.validate_entries(m.entries)
    add("entries", not problems,
        "条目字段齐全" if not problems else "; ".join(problems[:3]))

    # 清单与磁盘一致
    stale = []
    for pid, e in m.entries.items():
        addr = e.get("addr")
        if not addr:
            stale.append("%s 缺 addr" % pid)
        elif not store.has(str(addr)):
            stale.append("%s 的对象不在 CAS" % pid)
    add("cas", not stale,
        "清单对象全部在库" if not stale else "; ".join(stale[:3]))

    # 当前源码 vs 清单：按内容地址比。
    # 关键是要用**与 build 完全相同的变换链**（含 rebalance）算地址，
    # 否则「build 时 rebalance 过、比对时没 rebalance」会让同一份源码
    # 算出两个地址，每次 doctor 都误报 drift。
    drift = []
    for p in packs.values():
        probe = p if getattr(args, "rebalance", False) else p
        if getattr(args, "rebalance", False):
            splitter.rebalance(probe)
        try:
            addr = ig.address(ig.canonical_bytes(probe.to_dict()))
        except Exception:                       # noqa: BLE001
            drift.append(p.pack_id)
            continue
        cur = m.entries.get(p.pack_id) or {}
        if cur.get("addr") != addr:
            drift.append(p.pack_id)
    add("drift", not drift,
        "源码与清单一致" if not drift else
        "%d 个包已变更未重建：%s（加 --rebalance 以匹配 build 参数）"
        % (len(drift), ", ".join(drift[:5])),
        level="WARN" if drift else "OK")

    # 引用图
    g = linker.LinkGraph().from_packs(packs.values())
    cycles = g.find_cycles(limit=3)
    add("graph.cycles", not cycles,
        "无环" if not cycles else "成环：%s" % " ; ".join(
            "→".join(c) for c in cycles))
    dangling = g.dangling()
    add("graph.dangling", not dangling,
        "无悬空引用" if not dangling else "悬空：%s" % ", ".join(dangling[:5]))

    # 别名冲突
    table = resolver.AliasTable().from_packs(packs.values())
    coll = table.collisions()
    add("aliases", not coll,
        "%d 个别名无冲突" % sum(len(v) for v in table.to_dict().values())
        if not coll else "冲突：%s" % "; ".join(
            "%s→%s" % (k, ",".join(v)) for k, v in list(coll.items())[:3]))

    # must 占比（懒装载天花板）
    ratios = {p.pack_id: metrics.must_ratio(p) for p in packs.values()}
    fat = [k for k, v in ratios.items() if v > 0.9]
    add("must_ratio", not fat,
        "must 占比中位 %.0f%%" % (sorted(ratios.values())[len(ratios) // 2]
                                  * 100 if ratios else 0)
        if not fat else "must 占比过高（懒装载无效）：%s" % ", ".join(fat[:5]),
        level="WARN" if fat else "OK")

    ok_all = all(c["ok"] for c in checks)
    if not args.json:
        for c in checks:
            sym = {"OK": ui.sym("ok"), "WARN": "!", "FAIL":
                   ui.sym("fail")}.get(str(c["level"]), "?")
            print("%s %-16s %s" % (sym, c["name"], c["detail"]))
        print(ui.dim("检查 %d 项：通过 %d，提醒 %d，失败 %d"
                     % (len(checks),
                        sum(1 for c in checks if c["level"] == "OK"),
                        sum(1 for c in checks if c["level"] == "WARN"),
                        sum(1 for c in checks if c["level"] == "FAIL"))))
    _emit({"ok": ok_all, "checks": checks}, args.json)
    return 0 if ok_all else 5


# ---------------------------------------------------------------------------
# graph / savings / verify / gc
# ---------------------------------------------------------------------------

def graph_cmd(args: Any) -> int:
    packs = {p.pack_id: p for p in _build_packs(args)}
    g = linker.LinkGraph().from_packs(packs.values())
    stats = g.stats()
    if not args.json:
        print(ui.dim("节点 %d · 边 %d · 最大扇出 %d"
                     % (stats["nodes"], stats["edges"], stats["max_fanout"])))
        print("拓扑序：" + " → ".join(g.topo_order()[:20]))
        if stats["dangling"]:
            print(ui.warn("悬空引用：" + ", ".join(stats["dangling"])))
        if stats["cycles"]:
            for c in stats["cycles"]:
                print(ui.err("成环：" + " → ".join(c)))
    _emit({"stats": stats, "topo": g.topo_order(),
           "edges": g.edges()}, args.json)
    return 0


def savings_cmd(args: Any) -> int:
    packs = [p for p in _build_packs(args)]
    est = metrics.estimate_savings(packs, selected=args.selected,
                                   budget=args.budget,
                                   detail=args.detail)
    if not args.json:
        print("包数 %d · 索引态 %d t · 全文态 %d t · 按需 %d t"
              % (est["packs"], est["index"], est["full"], est["on_demand"]))
        print("  单包预算 %d t · must 占比 %.0f%%"
              % (est["per_pack_budget"], float(est["must_ratio"]) * 100))
        print(ui.ok("  相对全文态 %.1f%% · 相对索引态 %.2fx"
                    % (float(est["ratio_vs_full"]) * 100,
                       float(est["ratio_vs_index"]))))
    _emit(est, args.json)
    return 0


def verify_cmd(args: Any) -> int:
    store = _store(args)
    result = store.verify_all(limit=args.limit)
    ok = not result["corrupt"]
    if not args.json:
        print("%s 校验 %d 个对象 · 损坏 %d"
              % (ui.sym("ok") if ok else ui.sym("fail"),
                 result["checked"], len(result["corrupt"])))
        for a in result["corrupt"][:10]:
            print(ui.err("  损坏：%s" % ig.short(a)))
    _emit(result, args.json)
    return 0 if ok else 6


def gc_cmd(args: Any) -> int:
    store = _store(args)
    m = _manifest(args).load()
    reach = set()
    for pid, e in m.entries.items():
        addr = e.get("addr")
        if addr:
            reach.add(str(addr))
    gc_plan = gc_mod.plan(store, reachable_addrs=reach,
                          grace_days=args.grace_days)
    out = gc_mod.collect(store, gc_plan, apply=args.apply)
    if not args.json:
        print("计划回收 %d 个对象 · 可释放 %.1f KB（宽限期 %.1f 天）"
              % (len(gc_plan.drop), gc_plan.bytes_reclaimable / 1024.0,
                 args.grace_days))
        if args.apply:
            print(ui.ok("已删除 %d 个" % out["deleted"]))
        else:
            print(ui.dim("   dry-run：加 --apply 才会真正删除"))
            for a in gc_plan.drop[:10]:
                print("   待删 %s" % ig.short(a, 16))
    _emit(out, args.json)
    return 0
