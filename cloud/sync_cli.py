#!/usr/bin/env python3
"""PG → RPDSQL 自动同步命令行（手动执行 / cron / systemd timer）。

用法：
  python cloud/sync_cli.py --config cloud/config.json --once            # 跑一轮（首次自动全量，之后增量）
  python cloud/sync_cli.py --config cloud/config.json --once --full     # 强制全量
  python cloud/sync_cli.py --config cloud/config.json --once --table tenants --table users
  python cloud/sync_cli.py --config cloud/config.json --loop            # 常驻循环（等价于 server.py 内置 sync.enabled=true）
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from wkcloud.config import load_config  # noqa: E402
from wkcloud.store import RpdsqlStore, build_store  # noqa: E402
from wkcloud.syncing import PostgresSource, SyncEngine, resolve_sync_target, run_forever  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WellKnown Cloud: PostgreSQL -> RPDSQL sync")
    parser.add_argument("--config", default=None)
    parser.add_argument("--full", action="store_true", help="force full copy before incremental")
    parser.add_argument("--table", action="append", default=None, help="only sync given table (repeatable)")
    parser.add_argument("--loop", action="store_true", help="run forever instead of a single cycle")
    parser.add_argument("--interval", type=float, default=None, help="loop interval seconds (default from config)")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    cfg = load_config(args.config)
    store = build_store(cfg)
    if not isinstance(store, RpdsqlStore):
        print("sync CLI requires storage.driver=rpdsql", file=sys.stderr)
        return 2
    sync_cfg = cfg.get("sync", {}) or {}
    source_cfg = sync_cfg.get("source", {}) or {}
    source = PostgresSource(
        str(source_cfg.get("dsn") or ""),
        connect_timeout=int(source_cfg.get("connect_timeout_seconds", 5)),
    )
    engine = SyncEngine(cfg, source, resolve_sync_target(cfg, store), store)
    if args.table:
        engine.tables = list(args.table)

    try:
        if args.loop:
            stop_event = threading.Event()

            def _stop(signum, _frame) -> None:  # noqa: ANN001
                stop_event.set()

            for sig in (signal.SIGINT, signal.SIGTERM):
                signal.signal(sig, _stop)
            run_forever(engine, args.interval or float(sync_cfg.get("interval_seconds", 30)), stop_event)
            return 0

        results = engine.run_cycle(force_full=args.full)
        payload = [
            {"table": r.table, "ok": r.ok, "mode": r.mode, "rows": r.rows, "error": r.error}
            for r in results
        ]
        print(json.dumps({"results": payload}, ensure_ascii=False, indent=2))
        return 0 if all(r.ok for r in results) else 1
    finally:
        source.close()
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())