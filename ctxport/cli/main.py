"""命令行入口与参数解析。

为什么手写 argparse 而不是 click / typer：
零依赖。代价是要自己写子命令分发，但那不过是几十行。

两个刻意的设计：
  1. **每条带决策的命令都有 `--query`**：上下文装载的相关性完全取决于
     「这次要干什么」。不给 query 时退化为「只装 always + 高优先级」，
     并在输出里明确提示。
  2. **`--json` 是全局开关**，不是每个子命令各写一遍。
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any, Dict, List, Optional

from ctxport.cli import commands, ui
from ctxport.cli.const import VERSION_LINE
from ctxport.errors import CtxportError

EXIT_USAGE = 2
EXIT_INTERNAL = 10


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ctxport",
        description="可移植智能体上下文的编译与装载器",
        epilog="示例：ctxport compile --query \"把服务部署到测试环境\"",
    )
    p.add_argument("--root", default=".", help="工作区根目录（默认当前目录）")
    p.add_argument("--config", default=None, help="配置文件路径")
    p.add_argument("--profile", default=None, help="profile 名称（configs/presets）")
    p.add_argument("--json", action="store_true", help="机器可读输出")
    p.add_argument("--version", action="version", version=VERSION_LINE)

    sub = p.add_subparsers(dest="cmd")

    c = sub.add_parser("compile", help="编译上下文并落盘")
    c.add_argument("--query", default="", help="当前任务描述（影响技能选择）")
    c.add_argument("--cwd-dir", default=None, help="覆盖工作目录")
    c.add_argument("--include", default=None, help="强制装载的技能 id，逗号分隔")
    c.add_argument("--exclude", default=None, help="排除的技能 id，逗号分隔")
    c.add_argument("--files", default=None, help="显式附加的文件，逗号分隔或 glob")
    c.add_argument("--budget", type=int, default=None, help="覆盖总预算")
    c.add_argument("--strategy", default=None, help="覆盖预算策略")
    c.add_argument("--stdout", action="store_true", help="只输出到 stdout，不落盘")
    c.set_defaults(func=commands.compile_cmd)

    k = sub.add_parser("check", help="静态检查：模板/依赖/能力/工具/预算")
    k.add_argument("--query", default="", help="按指定任务做预算可行性检查")
    k.set_defaults(func=commands.check_cmd)

    e = sub.add_parser("explain", help="解释装载决策：为什么选了这个技能")
    e.add_argument("--query", default="", help="任务描述")
    e.add_argument("--include", default=None, help="强制装载的技能 id")
    e.add_argument("--tree", action="store_true", help="额外打印依赖图")
    e.set_defaults(func=commands.explain_cmd)

    b = sub.add_parser("budget", help="预算明细与降级情况")
    b.add_argument("--query", default="", help="任务描述")
    b.add_argument("--budget", type=int, default=None, help="覆盖总预算")
    b.add_argument("--strategy", default=None, help="覆盖预算策略")
    b.set_defaults(func=commands.budget_cmd)

    t = sub.add_parser("tools", help="工具清单与裁剪收益")
    t.add_argument("--detail", default=None,
                   choices=["full", "brief", "name_only"],
                   help="裁剪档位")
    t.set_defaults(func=commands.tools_cmd)

    cap = sub.add_parser("capabilities", help="能力矩阵与缺口")
    cap.set_defaults(func=commands.capabilities_cmd)

    cfg = sub.add_parser("config", help="查看生效配置")
    cfg.add_argument("--explain", action="store_true", help="显示与默认值的差异")
    cfg.set_defaults(func=commands.config_cmd)

    d = sub.add_parser("doctor", help="环境与工作区自检")
    d.set_defaults(func=doctor_cmd)

    g = sub.add_parser("gateway", help="启动 HTTP 网关")
    g.add_argument("--host", default="127.0.0.1")
    g.add_argument("--port", type=int, default=8787)
    g.add_argument("--cache-size", type=int, default=64)
    g.add_argument("--ttl", type=float, default=300.0)
    g.set_defaults(func=gateway_cmd)

    bm = sub.add_parser("bench", help="基准测试（可先用 ops synth 生成合成工作区）")
    bm.add_argument("--rounds", type=int, default=3)
    bm.add_argument("--query", default="", help="逗号分隔的查询集合")
    bm.add_argument("--synth", type=int, default=None,
                    help="先在 --root 下生成 N 个合成技能再测")
    bm.set_defaults(func=bench_cmd)

    v = sub.add_parser("version", help="版本")
    v.set_defaults(func=commands.version_cmd)

    _add_pack_parser(sub)

    return p


def _add_pack_parser(sub: Any) -> None:
    """`ctxport pack <子命令>`：上下文包全生命周期。

    单独抽一个函数，因为 pack 下面的子命令有 9 个，
    塞进 build_parser 会让主流程读不出重点。
    """
    from ctxport.cli import pack_cmd

    pk = sub.add_parser("pack", help="上下文包：构建/装载/诊断/回收")
    pks = pk.add_subparsers(dest="pack_cmd")

    def common(name: str, help_text: str) -> Any:
        sp = pks.add_parser(name, help=help_text)
        sp.add_argument("--pack-dir", default=None, help="CAS 根目录")
        sp.add_argument("--manifest-dir", default=None, help="清单目录")
        return sp

    b = common("build", "构建上下文包并写入 CAS 与清单")
    b.add_argument("--dry-run", action="store_true", help="只构建不写盘")
    b.add_argument("--rebalance", action="store_true",
                   help="把 must 占比压到 75% 以下（推荐）")
    b.set_defaults(func=pack_cmd.build_cmd)

    ls = common("list", "列出清单里的包")
    ls.set_defaults(func=pack_cmd.list_cmd)

    sh = common("show", "查看一个包的片段结构")
    sh.add_argument("name", help="包名或别名")
    sh.add_argument("--body", action="store_true", help="打印片段正文")
    sh.set_defaults(func=pack_cmd.show_cmd)

    ld = common("load", "按预算装载一个包并打印上下文")
    ld.add_argument("name", help="包名或别名")
    ld.add_argument("--budget", type=int, default=None, help="token 预算")
    ld.add_argument("--fragment", default=None, help="只装这些片段，逗号分隔")
    ld.add_argument("--no-expand", action="store_true", help="不展开跨包引用")
    ld.add_argument("--depth", type=int, default=2, help="引用展开深度")
    ld.add_argument("--per-pack-budget", type=int, default=None,
                    help="被引用包的装载预算")
    ld.add_argument("--meta", action="store_true", help="打印装载元信息")
    ld.set_defaults(func=pack_cmd.load_cmd)

    ex = common("explain", "逐片段解释装载决策")
    ex.add_argument("name", help="包名或别名")
    ex.add_argument("--budget", type=int, default=None)
    ex.set_defaults(func=pack_cmd.explain_cmd)

    dc = common("doctor", "清单/CAS/引用全量体检")
    dc.add_argument("--rebalance", action="store_true",
                    help="按 build --rebalance 的口径比对漂移")
    dc.set_defaults(func=pack_cmd.doctor_cmd)

    gr = common("graph", "跨包引用图")
    gr.set_defaults(func=pack_cmd.graph_cmd)

    sv = common("savings", "懒装载收益估算")
    sv.add_argument("--selected", type=int, default=1, help="同时装载的包数")
    sv.add_argument("--budget", type=int, default=4000, help="总预算")
    sv.add_argument("--detail", default="brief",
                    choices=["none", "brief", "full"], help="索引详细度")
    sv.set_defaults(func=pack_cmd.savings_cmd)

    vf = common("verify", "校验 CAS 对象完整性")
    vf.add_argument("--limit", type=int, default=0, help="只校验前 N 个")
    vf.set_defaults(func=pack_cmd.verify_cmd)

    gc = common("gc", "回收不可达对象（默认 dry-run）")
    gc.add_argument("--apply", action="store_true", help="真正删除")
    gc.add_argument("--grace-days", type=float, default=7.0,
                    help="宽限期，天数")
    gc.set_defaults(func=pack_cmd.gc_cmd)


def doctor_cmd(args: Any) -> int:
    from ctxport.ops import doctor
    items = doctor.run(args.root, args.config or "", args.profile)
    return doctor.render(items, args.json)


def gateway_cmd(args: Any) -> int:
    from ctxport.gateway import server
    server.serve(args.root, args.host, args.port, args.cache_size, args.ttl,
                 args.profile or "")
    return 0


def bench_cmd(args: Any) -> int:
    from ctxport.cli import ui
    from ctxport.config import loader as cfg_loader
    from ctxport.ops import bench

    if args.synth:
        stats = bench.write_workspace(args.root, skills=args.synth)
        print(ui.ok("%s 合成工作区: %s" % (ui.sym("ok"), stats)))
        # 合成后需要重载配置（可能有新加的 specs）
    lc = cfg_loader.load(args.root, args.config, args.profile)
    queries = [q.strip() for q in (args.query or "").split(",") if q.strip()]
    data = bench.bench(args.root, lc.data, args.rounds, queries or None)
    if args.json:
        from ctxport.util import jsonx
        print(jsonx.dumps_stable(data))
        return 0
    print(ui.section("基准"))
    for line in bench.render_bench(data):
        print("  " + line)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not getattr(args, "cmd", None):
        parser.print_help()
        return 0

    # ---- 环境自检：这一步做一次，避免每个命令都写一遍 ----
    if not os.path.isdir(args.root):
        print(ui.err("✗ --root 指向的目录不存在: %s" % args.root))
        return EXIT_USAGE

    try:
        return int(args.func(args) or 0)
    except CtxportError as exc:
        print(ui.err("✗ %s" % exc))
        if os.environ.get("CTXPORT_DEBUG"):
            import traceback
            traceback.print_exc()
        return getattr(exc, "exit_code", 1)
    except KeyboardInterrupt:
        print(ui.warn("已中断"))
        return 130
    except Exception as exc:                # noqa: BLE001
        print(ui.err("✗ 内部错误: %s: %s" % (type(exc).__name__, exc)))
        print(ui.dim("  设置 CTXPORT_DEBUG=1 可打印堆栈"))
        if os.environ.get("CTXPORT_DEBUG"):
            import traceback
            traceback.print_exc()
        return EXIT_INTERNAL


if __name__ == "__main__":
    sys.exit(main())
