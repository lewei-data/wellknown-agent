"""WellKnown Cloud 配置加载：JSON 文件 + 环境变量覆盖。

配置文件路径优先级：--config 参数 > 环境变量 WKCLOUD_CONFIG > 仓库内
cloud/config.json。敏感字段可用环境变量覆盖，避免把密码写进仓库文件。
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "cloud" / "config.json"

DEFAULTS: dict[str, Any] = {
    "server": {
        "host": "0.0.0.0",
        "port": 9161,
        "max_body_bytes": 64 * 1024 * 1024,
        "request_timeout_seconds": 120,
    },
    "admin": {
        "token": "",
    },
    "storage": {
        "driver": "rpdsql",  # rpdsql | memory
        "auto_migrate": True,
    },
    "rpdsql_cluster": {
        "aggregator": {"host": "192.168.31.207", "port": 13316},
        # leaf 仅作拓扑清单（运维/巡检展示），客户端只连 aggregator。
        "leaves": [],
        "database": "wkcloud",
        "user": "wkcloud",
        "password": "",
        "charset": "utf8mb4",
        "connect_timeout_seconds": 5,
        "read_timeout_seconds": 60,
        "write_timeout_seconds": 60,
        "pool_size": 4,
    },
    "signing": {
        "clock_skew_seconds": 300,
        "nonce_ttl_seconds": 600,
    },
    "models": {
        # 各能力的上游（OpenAI 兼容）。留空 upstream_url 表示该能力未开通，调用返回 503。
        "chat": {"upstream_url": "", "api_key": "", "upstream_model": "", "timeout_seconds": 300},
        "vlm": {"upstream_url": "", "api_key": "", "upstream_model": "", "timeout_seconds": 300},
        "embedding": {"upstream_url": "", "api_key": "", "upstream_model": "", "timeout_seconds": 120},
        "rerank": {"upstream_url": "", "api_key": "", "upstream_model": "", "timeout_seconds": 120},
    },
    "docreader": {
        # 可选的本地 docreader HTTP 服务基址（POST /read）；配置后复杂格式交给它解析。
        "upstream_url": "",
        "upstream_timeout_seconds": 900,
        "workers": 2,
        "max_file_bytes": 200 * 1024 * 1024,
        "url_fetch_timeout_seconds": 60,
        "max_url_bytes": 100 * 1024 * 1024,
    },
    "sync": {
        "enabled": False,
        "source": {
            "dsn": "",
            "connect_timeout_seconds": 5,
        },
        "tables": [],
        "auto_create_tables": True,
        "interval_seconds": 30,
        "full_sync_interval_seconds": 86400,
        "batch_size": 500,
        # 同步写入的 RPDSQL 库；留空或与 rpdsql_cluster.database 相同则复用主库。
        "target_database": "",
        "watermark_column": "updated_at",
        "delete_missing": False,
        "type_overrides": {},
        "column_renames": {},
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _apply_env_overrides(cfg: dict[str, Any]) -> None:
    server = cfg["server"]
    if _env("WKCLOUD_HOST"):
        server["host"] = _env("WKCLOUD_HOST")
    if _env("WKCLOUD_PORT"):
        server["port"] = int(_env("WKCLOUD_PORT"))
    if _env("WKCLOUD_ADMIN_TOKEN"):
        cfg["admin"]["token"] = _env("WKCLOUD_ADMIN_TOKEN")

    cluster = cfg["rpdsql_cluster"]
    agg = cluster["aggregator"]
    if _env("WKCLOUD_RPDSQL_HOST"):
        agg["host"] = _env("WKCLOUD_RPDSQL_HOST")
    if _env("WKCLOUD_RPDSQL_PORT"):
        agg["port"] = int(_env("WKCLOUD_RPDSQL_PORT"))
    if _env("WKCLOUD_RPDSQL_DATABASE"):
        cluster["database"] = _env("WKCLOUD_RPDSQL_DATABASE")
    if _env("WKCLOUD_RPDSQL_USER"):
        cluster["user"] = _env("WKCLOUD_RPDSQL_USER")
    if "WKCLOUD_RPDSQL_PASSWORD" in os.environ:
        cluster["password"] = os.environ["WKCLOUD_RPDSQL_PASSWORD"]

    source = cfg["sync"]["source"]
    if _env("WKCLOUD_SYNC_PG_DSN"):
        source["dsn"] = _env("WKCLOUD_SYNC_PG_DSN")
    if _env("WKCLOUD_SYNC_ENABLED"):
        cfg["sync"]["enabled"] = _env("WKCLOUD_SYNC_ENABLED").lower() in ("1", "true", "yes", "on")


def load_config(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """加载配置；文件不存在时仅使用默认值 + 环境变量。"""
    config_path = Path(path or _env("WKCLOUD_CONFIG") or DEFAULT_CONFIG_PATH)
    raw: dict[str, Any] = {}
    if config_path.is_file():
        with config_path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
    cfg = _deep_merge(DEFAULTS, raw)
    _apply_env_overrides(cfg)
    return cfg