"""WellKnown Cloud 模型代理：把已签名的请求转发到配置的上游 OpenAI 兼容服务。

能力与路径（与应用侧客户端对齐）：
  POST /api/v1/chat/completions -> models.chat（请求体带 image_url 且配置了 models.vlm 时走 models.vlm）
  POST /api/v1/embeddings       -> models.embedding
  POST /api/v1/rerank           -> models.rerank
"""

from __future__ import annotations

import http.client
import json
import ssl
import urllib.parse
from typing import Any, Iterable

PATH_CAPABILITY = {
    "/api/v1/chat/completions": "chat",
    "/api/v1/embeddings": "embedding",
    "/api/v1/rerank": "rerank",
}


class UpstreamNotConfigured(Exception):
    def __init__(self, capability: str):
        super().__init__(f"upstream for capability {capability!r} is not configured")
        self.capability = capability


class UpstreamError(Exception):
    pass


class ProxyResponse:
    def __init__(self, status: int, headers: dict[str, str], conn: http.client.HTTPConnection, resp: http.client.HTTPResponse):
        self.status = status
        self.headers = headers
        self._conn = conn
        self._resp = resp

    @property
    def is_stream(self) -> bool:
        return "text/event-stream" in self.headers.get("content-type", "").lower()

    def iter_chunks(self, chunk_size: int = 8192) -> Iterable[bytes]:
        while True:
            chunk = self._resp.read(chunk_size)
            if not chunk:
                break
            yield chunk

    def read_all(self, max_bytes: int = 64 * 1024 * 1024) -> bytes:
        chunks: list[bytes] = []
        total = 0
        for chunk in self.iter_chunks():
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                raise UpstreamError("upstream response exceeds max_bytes")
        return b"".join(chunks)

    def close(self) -> None:
        try:
            self._resp.close()
        finally:
            self._conn.close()


class ModelProxy:
    def __init__(self, cfg: dict[str, Any]):
        self.models: dict[str, dict[str, Any]] = cfg.get("models", {}) or {}

    def capability_for_path(self, path: str) -> str | None:
        return PATH_CAPABILITY.get(path)

    def _select_capability(self, capability: str, body: bytes) -> str:
        if capability == "chat":
            vlm = self.models.get("vlm") or {}
            if vlm.get("upstream_url") and b"image_url" in body:
                return "vlm"
        return capability

    def open(self, capability: str, body: bytes, accept: str = "") -> ProxyResponse:
        chosen = self._select_capability(capability, body)
        upstream = self.models.get(chosen) or {}
        url = str(upstream.get("upstream_url") or "").strip()
        if not url:
            # chat 未配置时回退到 vlm 的配置（反向兼容只配了一个上游的场景）
            fallback_key = "vlm" if chosen == "chat" else "chat"
            fb = self.models.get(fallback_key) or {}
            if capability == "chat" and chosen == "chat" and fb.get("upstream_url") and b"image_url" in body:
                upstream, url = fb, str(fb.get("upstream_url")).strip()
            if not url:
                raise UpstreamNotConfigured(capability)

        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise UpstreamError(f"invalid upstream_url: {url}")
        timeout = float(upstream.get("timeout_seconds", 300))
        if parts.scheme == "https":
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                parts.hostname, parts.port, timeout=timeout, context=ssl.create_default_context()
            )
        else:
            conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        upstream_model = str(upstream.get("upstream_model") or "").strip()
        if upstream_model:
            body = replace_model_name(body, upstream_model)
        headers = {
            "Content-Type": "application/json",
            "Content-Length": str(len(body)),
        }
        if accept:
            headers["Accept"] = accept
        api_key = str(upstream.get("api_key") or "").strip()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            conn.request("POST", path, body=body, headers=headers)
            resp = conn.getresponse()
        except Exception:
            conn.close()
            raise
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return ProxyResponse(resp.status, resp_headers, conn, resp)


def replace_model_name(body: bytes, model_name: str) -> bytes:
    """把请求体里的 model 改成上游认识的模型名（应用侧云模型固定叫 chat/embedding/rerank/vlm）。"""
    try:
        data = json.loads(body.decode("utf-8"))
    except Exception:  # noqa: BLE001
        return body
    if not isinstance(data, dict):
        return body
    data["model"] = model_name
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def extract_model_name(body: bytes) -> str:
    try:
        data = json.loads(body.decode("utf-8"))
        if isinstance(data, dict) and data.get("model"):
            return str(data["model"])[:64]
    except Exception:  # noqa: BLE001
        pass
    return ""