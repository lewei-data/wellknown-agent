#!/usr/bin/env python3
"""WellKnown Cloud 服务入口。

用法：
  python cloud/server.py --config cloud/config.json
环境变量：
  WKCLOUD_CONFIG、WKCLOUD_HOST、WKCLOUD_PORT、WKCLOUD_ADMIN_TOKEN、
  WKCLOUD_RPDSQL_HOST/PORT/DATABASE/USER/PASSWORD、
  WKCLOUD_SYNC_PG_DSN、WKCLOUD_SYNC_ENABLED
"""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import threading
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from wkcloud.app import CloudApp, create_server  # noqa: E402
from wkcloud.config import load_config  # noqa: E402
from wkcloud.store import CloudStoreBase, RpdsqlStore, build_store  # noqa: E402
from wkcloud.syncing import PostgresSource, SyncEngine, resolve_sync_target, run_forever  # noqa: E402

log = logging.getLogger("wkcloud.server")


def build_sync_engine(cfg: dict[str, Any], store: CloudStoreBase) -> SyncEngine:
    if not isinstance(store, RpdsqlStore):
        raise RuntimeError("sync requires storage.driver=rpdsql")
    sync_cfg = cfg.get("sync", {}) or {}
    source_cfg = sync_cfg.get("source", {}) or {}
    source = PostgresSource(
        str(source_cfg.get("dsn") or ""),
        connect_timeout=int(source_cfg.get("connect_timeout_seconds", 5)),
    )
    return SyncEngine(cfg, source, resolve_sync_target(cfg, store), store)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WellKnown Cloud server")
    parser.add_argument("--config", default=None, help="config JSON path (default: cloud/config.json or WKCLOUD_CONFIG)")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    cfg = load_config(args.config)
    store = build_store(cfg)
    app = CloudApp(cfg, store)
    server = create_server(cfg, app)
    app.start()

    stop_event = threading.Event()
    sync_thread: threading.Thread | None = None
    sync_cfg = cfg.get("sync", {}) or {}
    if sync_cfg.get("enabled"):
        try:
            engine = build_sync_engine(cfg, store)
        except Exception as exc:  # noqa: BLE001
            log.error("sync disabled: %s", exc)
        else:
            sync_thread = threading.Thread(
                target=run_forever,
                args=(engine, float(sync_cfg.get("interval_seconds", 30)), stop_event),
                name="wkcloud-sync",
                daemon=True,
            )
            sync_thread.start()
            log.info(
                "pg->rpdsql sync started: tables=%s interval=%ss",
                engine.tables or ["*"],
                sync_cfg.get("interval_seconds", 30),
            )

    def _shutdown(signum, _frame) -> None:  # noqa: ANN001
        log.info("received signal %s, shutting down", signum)
        stop_event.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _shutdown)
        except (ValueError, OSError):  # pragma: no cover - 非主线程
            pass

    host, port = server.server_address[:2]
    log.info("WellKnown Cloud listening on http://%s:%s (storage=%s)", host, port, store.driver)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        stop_event.set()
        app.stop()
        server.server_close()
        if sync_thread is not None:
            sync_thread.join(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())