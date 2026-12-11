"""命令行入口：python -m wkindex <command>"""
from __future__ import annotations

import argparse
import sys

from . import config, pipeline, store


def build() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="wkindex", description="GEO/AEO/A2A 每日扫描与三层指数")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--cohort", default="global", choices=["global", "cn", "all"])
        sp.add_argument("--limit", type=int, default=0)
        sp.add_argument("--date", default=None)

    sub.add_parser("seed", help="把基准站导入 site 表")

    s = sub.add_parser("scan", help="每日扫描")
    common(s)
    s.add_argument("--workers", type=int, default=24)
    s.add_argument("--timeout", type=float, default=8.0)
    s.add_argument("--shard", action="store_true", help="只跑当天分片的首页（配合每日全量声明文件）")
    s.add_argument("--resume", action="store_true", help="跳过当日已有观测的站点")

    s = sub.add_parser("score", help="按特征打分")
    common(s)

    s = sub.add_parser("index", help="聚合指数")
    common(s)
    s.add_argument("--base", default=None)

    s = sub.add_parser("report", help="生成日报与 JSON")
    common(s)

    s = sub.add_parser("monthly", help="生成月报（指数变化、退化率、异动）")
    common(s)
    s.add_argument("--month", default=None, help="YYYY-MM，默认当月")

    sub.add_parser("status", help="查看运行状态")

    s = sub.add_parser("pipeline", help="scan + score + index + report")
    common(s)
    s.add_argument("--workers", type=int, default=24)
    s.add_argument("--timeout", type=float, default=8.0)
    s.add_argument("--shard", action="store_true")
    s.add_argument("--resume", action="store_true")
    s.add_argument("--base", default=None)

    return p


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    args = build().parse_args(argv)
    store.connect()
    if args.cmd == "seed":
        pipeline.cmd_seed(args)
    elif args.cmd == "scan":
        pipeline.cmd_scan(args)
    elif args.cmd == "score":
        pipeline.cmd_score(args)
    elif args.cmd == "index":
        pipeline.cmd_index(args)
    elif args.cmd == "report":
        pipeline.cmd_report(args)
    elif args.cmd == "monthly":
        pipeline.cmd_monthly(args)
    elif args.cmd == "status":
        pipeline.cmd_status(args)
    elif args.cmd == "pipeline":
        pipeline.cmd_scan(args)
        pipeline.cmd_score(args)
        pipeline.cmd_index(args)
        pipeline.cmd_report(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
