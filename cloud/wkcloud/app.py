"""WellKnown Cloud HTTP 服务（标准库 ThreadingHTTPServer）。

业务路由（签名鉴权，与后端 modelsutils.Sign 对齐）：
  GET  /api/v1/health
  POST /api/v1/chat/completions
  POST /api/v1/embeddings
  POST /api/v1/rerank
  POST /api/v1/doc/reader
  GET  /api/v1/doc/reader/<task_id>

管理路由（Authorization: Bearer <admin.token>）：
  POST   /admin/apps          签发 APPID / APPSECRET
  GET    /admin/apps          列出应用（不含密钥）
  DELETE /admin/apps/<app_id> 停用并删除应用
  GET    /admin/sync/status   PG → RPDSQL 同步状态
  GET    /admin/status        服务与 RPDSQL 集群连通性

探活：GET /healthz
"""

from __future__ import annotations

import hmac
import json
import logging
import re
import secrets
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import unquote, urlsplit

from . import __version__, signing
from .docreader import DocReaderService
from .model_proxy import ModelProxy, UpstreamError, UpstreamNotConfigured, extract_model_name
from .store import CloudStoreBase, utc_now_str

log = logging.getLogger("wkcloud.http")

DOC_TASK_RE = re.compile(r"^/api/v1/doc/reader/([A-Za-z0-9_-]+)$")
ADMIN_APP_RE = re.compile(r"^/admin/apps/([A-Za-z0-9_.:-]+)$")


class CloudApp:
    def __init__(
        self,
        cfg: dict[str, Any],
        store: CloudStoreBase,
        docreader: DocReaderService | None = None,
        proxy: ModelProxy | None = None,
    ):
        self.cfg = cfg
        self.store = store
        self.proxy = proxy or ModelProxy(cfg)
        self.docreader = docreader or DocReaderService(cfg, store)
        signing_cfg = cfg.get("signing", {}) or {}
        self.clock_skew_seconds = int(signing_cfg.get("clock_skew_seconds", 300))
        self.nonces = signing.NonceCache(int(signing_cfg.get("nonce_ttl_seconds", 600)))
        self.admin_token = str(cfg.get("admin", {}).get("token") or "")
        self.max_body_bytes = int(cfg.get("server", {}).get("max_body_bytes", 64 * 1024 * 1024))

    # ---- 生命周期 ----
    def start(self) -> None:
        self.docreader.start()

    def stop(self) -> None:
        self.docreader.stop()
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass

    # ---- 签名 ----
    def lookup_secret(self, app_id: str) -> str | None:
        app = self.store.get_app(app_id)
        if not app:
            return None
        if str(app.get("status") or "active") != "active":
            return None
        secret = str(app.get("app_secret") or "")
        return secret or None

    def verify(self, headers: Any, body: bytes) -> str:
        return signing.verify(
            headers,
            body,
            self.lookup_secret,
            clock_skew_seconds=self.clock_skew_seconds,
            nonces=self.nonces,
        )

    # ---- 管理 ----
    def create_app(self, app_id: str | None = None, app_secret: str | None = None, app_name: str = "") -> dict[str, Any]:
        app_id = (app_id or "").strip() or f"wk_{secrets.token_hex(8)}"
        if not re.match(r"^[A-Za-z0-9_.-]{3,64}$", app_id):
            raise ValueError("app_id must match [A-Za-z0-9_.-]{3,64}")
        app_secret = (app_secret or "").strip() or f"wks_{secrets.token_hex(24)}"
        now = utc_now_str()
        existing = self.store.get_app(app_id)
        app = {
            "app_id": app_id,
            "app_secret": app_secret,
            "app_name": app_name[:128],
            "status": "active",
            "created_at": existing["created_at"] if existing else now,
            "updated_at": now,
        }
        self.store.upsert_app(app)
        return app

    def record_usage(
        self, app_id: str, capability: str, model_name: str, status_code: int, latency_ms: int, error: str = ""
    ) -> None:
        try:
            self.store.record_usage(
                {
                    "usage_id": uuid.uuid4().hex,
                    "app_id": app_id,
                    "capability": capability,
                    "model_name": model_name[:64],
                    "status_code": int(status_code),
                    "latency_ms": int(latency_ms),
                    "error_message": (error or "")[:240],
                    "created_at": utc_now_str(),
                }
            )
        except Exception:  # noqa: BLE001 - 调用记录失败不影响主流程
            log.exception("record usage failed")


class CloudRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"WellKnownCloud/{__version__}"
    app: CloudApp  # 由 create_server 注入到 server 上后透传

    # ---- 基础工具 ----
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        log.info("%s %s", self.address_string(), fmt % args)

    @property
    def cloud(self) -> CloudApp:
        return self.server.cloud_app  # type: ignore[attr-defined]

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status: int, message: str) -> None:
        self._send_json(status, {"error": message})

    def _read_body(self) -> bytes:
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            return b""
        try:
            length = int(length_header)
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length < 0 or length > self.cloud.max_body_bytes:
            raise OverflowError("request body too large")
        data = self.rfile.read(length) if length else b""
        return data

    def _path(self) -> str:
        return urlsplit(self.path).path.rstrip("/") or "/"

    def _require_signature(self, body: bytes) -> str | None:
        try:
            return self.cloud.verify(self.headers, body)
        except signing.SignatureError as exc:
            log.warning("signature rejected: %s", exc)
            self._error(exc.status, str(exc))
            return None

    def _require_admin(self) -> bool:
        token = self.cloud.admin_token
        if not token:
            self._error(403, "admin api disabled: admin.token is empty")
            return False
        header = self.headers.get("Authorization") or ""
        prefix = "Bearer "
        supplied = header[len(prefix) :].strip() if header.startswith(prefix) else ""
        if not supplied or not hmac.compare_digest(supplied, token):
            self._error(401, "admin token required")
            return False
        return True

    # ---- 路由 ----
    def do_GET(self) -> None:  # noqa: N802
        path = self._path()
        if path == "/healthz":
            self._send_json(200, {"status": "ok", "service": "wellknown-cloud", "storage": self.cloud.store.driver})
            return
        if path == "/api/v1/health":
            if self._require_signature(b"") is None:
                return
            self._send_json(200, {"status": "ok", "service": "wellknown-cloud"})
            return
        match = DOC_TASK_RE.match(path)
        if match:
            app_id = self._require_signature(b"")
            if app_id is None:
                return
            task_id = unquote(match.group(1))
            task = self.cloud.docreader.get_task(task_id, app_id)
            if task is None:
                self._error(404, "task not found")
                return
            self._send_json(200, task)
            return
        if path == "/admin/apps":
            if not self._require_admin():
                return
            apps = [
                {k: v for k, v in app.items() if k != "app_secret"} for app in self.cloud.store.list_apps()
            ]
            self._send_json(200, {"apps": apps})
            return
        if path == "/admin/sync/status":
            if not self._require_admin():
                return
            states = self.cloud.store.list_sync_states()
            self._send_json(200, {"states": states})
            return
        if path == "/admin/status":
            if not self._require_admin():
                return
            cluster = self.cloud.cfg.get("rpdsql_cluster", {}) or {}
            agg = cluster.get("aggregator", {}) or {}
            self._send_json(
                200,
                {
                    "service": "wellknown-cloud",
                    "version": __version__,
                    "storage": self.cloud.store.driver,
                    "storage_ok": self.cloud.store.ping(),
                    "rpdsql_cluster": {
                        "aggregator": f"{agg.get('host', '')}:{agg.get('port', '')}",
                        "leaves": cluster.get("leaves", []),
                        "database": cluster.get("database", ""),
                    },
                },
            )
            return
        self._error(404, "not found")

    def do_POST(self) -> None:  # noqa: N802
        path = self._path()
        try:
            body = self._read_body()
        except OverflowError as exc:
            self._error(413, str(exc))
            return
        except ValueError as exc:
            self._error(400, str(exc))
            return

        if path.startswith("/admin/"):
            if not self._require_admin():
                return
            if path == "/admin/apps":
                self._handle_admin_create_app(body)
                return
            self._error(404, "not found")
            return

        if path == "/api/v1/doc/reader":
            app_id = self._require_signature(body)
            if app_id is None:
                return
            try:
                payload = json.loads(body.decode("utf-8") or "{}")
            except ValueError:
                self._error(400, "invalid JSON body")
                return
            try:
                submit = self.cloud.docreader.submit(app_id, payload)
            except ValueError as exc:
                self._error(400, str(exc))
                return
            except Exception:  # noqa: BLE001
                log.exception("doc reader submit failed")
                self._error(500, "failed to create doc parse task")
                return
            self._send_json(202, submit)
            return

        capability = self.cloud.proxy.capability_for_path(path)
        if capability:
            app_id = self._require_signature(body)
            if app_id is None:
                return
            self._handle_model_proxy(capability, app_id, body)
            return

        self._error(404, "not found")

    def do_DELETE(self) -> None:  # noqa: N802
        path = self._path()
        if path.startswith("/admin/"):
            if not self._require_admin():
                return
            match = ADMIN_APP_RE.match(path)
            if match:
                app_id = unquote(match.group(1))
                if self.cloud.store.get_app(app_id) is None:
                    self._error(404, "app not found")
                    return
                self.cloud.store.delete_app(app_id)
                self._send_json(200, {"deleted": True, "app_id": app_id})
                return
            self._error(404, "not found")
            return
        self._error(404, "not found")

    # ---- 具体处理 ----
    def _handle_admin_create_app(self, body: bytes) -> None:
        try:
            payload = json.loads(body.decode("utf-8") or "{}")
        except ValueError:
            self._error(400, "invalid JSON body")
            return
        if not isinstance(payload, dict):
            self._error(400, "JSON object required")
            return
        try:
            app = self.cloud.create_app(
                app_id=payload.get("app_id"),
                app_secret=payload.get("app_secret"),
                app_name=str(payload.get("app_name") or ""),
            )
        except ValueError as exc:
            self._error(400, str(exc))
            return
        self._send_json(200, app)

    def _handle_model_proxy(self, capability: str, app_id: str, body: bytes) -> None:
        started = time.time()
        model_name = extract_model_name(body)
        accept = self.headers.get("Accept") or ""
        try:
            upstream = self.cloud.proxy.open(capability, body, accept=accept)
        except UpstreamNotConfigured as exc:
            self.cloud.record_usage(app_id, capability, model_name, 503, 0, str(exc))
            self._error(503, str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            log.warning("model proxy upstream error: %s", exc)
            self.cloud.record_usage(app_id, capability, model_name, 502, 0, str(exc))
            self._error(502, f"upstream request failed: {exc}")
            return

        try:
            status = upstream.status
            content_type = upstream.headers.get("content-type", "application/json")
            if upstream.is_stream:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                try:
                    for chunk in upstream.iter_chunks():
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                self.cloud.record_usage(
                    app_id, capability, model_name, status, int((time.time() - started) * 1000)
                )
                return
            resp_body = upstream.read_all()
            err = "" if status < 400 else resp_body[:240].decode("utf-8", errors="replace")
            # 先记调用记录再回包，避免客户端拿到响应后立即查询记录时的竞态
            self.cloud.record_usage(
                app_id, capability, model_name, status, int((time.time() - started) * 1000), err
            )
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            self.wfile.write(resp_body)
        except UpstreamError as exc:
            self.cloud.record_usage(app_id, capability, model_name, 502, 0, str(exc))
            self._error(502, str(exc))
        finally:
            upstream.close()


class CloudHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], cloud_app: CloudApp):
        super().__init__(addr, CloudRequestHandler)
        self.cloud_app = cloud_app


def create_server(cfg: dict[str, Any], cloud_app: CloudApp) -> CloudHTTPServer:
    server_cfg = cfg.get("server", {}) or {}
    host = str(server_cfg.get("host", "0.0.0.0"))
    port = int(server_cfg.get("port", 9160))
    return CloudHTTPServer((host, port), cloud_app)