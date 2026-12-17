"""WellKnown Cloud 请求签名（与后端 internal/models/utils/signer.go 对齐）。

签名串：把 x-appid / x-api-key / x-request-id / x-timestamp / x-nonce / body
（body 为请求体的 MD5，空请求体按 "{}" 处理）按 key 字典序排列，做 RFC3986
编码后以 "&" 拼接，再取 MD5 作为 X-Signature。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import string
import threading
import time
from typing import Callable, Mapping
from urllib.parse import quote

NONCE_CHARS = string.ascii_letters + string.digits

HEADER_APP_ID = "X-APPID"
HEADER_API_KEY = "X-API-Key"
HEADER_REQUEST_ID = "X-Request-ID"
HEADER_TIMESTAMP = "X-Timestamp"
HEADER_NONCE = "X-Nonce"
HEADER_SIGNATURE = "X-Signature"

REQUIRED_HEADERS = (
    HEADER_APP_ID,
    HEADER_API_KEY,
    HEADER_REQUEST_ID,
    HEADER_TIMESTAMP,
    HEADER_NONCE,
    HEADER_SIGNATURE,
)


class SignatureError(Exception):
    """签名鉴权失败；status 为建议返回的 HTTP 状态码。"""

    def __init__(self, message: str, status: int = 401):
        super().__init__(message)
        self.status = status


def md5_hex(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def rfc3986_encode(value: str) -> str:
    return quote(value, safe="-_.~")


def _canonical_string(params: Mapping[str, str]) -> str:
    parts = [f"{rfc3986_encode(k)}={rfc3986_encode(params[k])}" for k in sorted(params)]
    return "&".join(parts)


def sign(
    app_id: str,
    api_key: str,
    request_id: str,
    body_json: str,
    *,
    timestamp: str | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    """生成与 Go 侧一致的签名请求头。"""
    ts = timestamp if timestamp is not None else str(int(time.time()))
    if nonce is None:
        nonce = "".join(secrets.choice(NONCE_CHARS) for _ in range(16))
    body = body_json or "{}"
    params = {
        "x-appid": app_id,
        "x-api-key": api_key,
        "x-request-id": request_id,
        "x-timestamp": ts,
        "x-nonce": nonce,
        "body": md5_hex(body),
    }
    signature = md5_hex(_canonical_string(params))
    return {
        HEADER_APP_ID: app_id,
        HEADER_API_KEY: api_key,
        HEADER_REQUEST_ID: request_id,
        HEADER_TIMESTAMP: ts,
        HEADER_NONCE: nonce,
        HEADER_SIGNATURE: signature,
    }


class NonceCache:
    """进程内 nonce 去重（防同一请求重放）。"""

    def __init__(self, ttl_seconds: int, clock: Callable[[], float] = time.time):
        self._ttl = max(0, int(ttl_seconds))
        self._clock = clock
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def check_and_remember(self, nonce: str) -> bool:
        """返回 True 表示首次出现；False 表示重放。ttl<=0 时不做去重。"""
        if self._ttl <= 0:
            return True
        now = self._clock()
        with self._lock:
            expired = [k for k, exp in self._seen.items() if exp <= now]
            for k in expired:
                self._seen.pop(k, None)
            if nonce in self._seen:
                return False
            self._seen[nonce] = now + self._ttl
            return True


def _header(headers: Mapping[str, str], name: str) -> str:
    # HTTP 头名大小写不敏感
    if name in headers:
        return headers[name]
    lower = name.lower()
    for k, v in headers.items():
        if k.lower() == lower:
            return v
    return ""


def verify(
    headers: Mapping[str, str],
    body: bytes | str | None,
    lookup_secret: Callable[[str], str | None],
    *,
    clock_skew_seconds: int = 300,
    nonces: NonceCache | None = None,
    now: float | None = None,
) -> str:
    """校验签名，返回通过校验的 app_id。失败抛 SignatureError。"""
    values = {name: _header(headers, name).strip() for name in REQUIRED_HEADERS}
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise SignatureError(f"missing signature headers: {', '.join(missing)}")

    app_id = values[HEADER_APP_ID]
    api_key = values[HEADER_API_KEY]

    secret = lookup_secret(app_id)
    if not secret:
        raise SignatureError("unknown APPID")
    if not hmac.compare_digest(secret, api_key):
        raise SignatureError("invalid APPID or APPSECRET")

    try:
        ts = int(values[HEADER_TIMESTAMP])
    except ValueError as exc:
        raise SignatureError("invalid X-Timestamp") from exc
    current = time.time() if now is None else now
    if clock_skew_seconds > 0 and abs(current - ts) > clock_skew_seconds:
        raise SignatureError("signature timestamp expired")

    if isinstance(body, bytes):
        body_text = body.decode("utf-8", errors="replace")
    else:
        body_text = body or ""
    if not body_text:
        body_text = "{}"

    expected = sign(
        app_id,
        api_key,
        values[HEADER_REQUEST_ID],
        body_text,
        timestamp=values[HEADER_TIMESTAMP],
        nonce=values[HEADER_NONCE],
    )[HEADER_SIGNATURE]
    if not hmac.compare_digest(expected, values[HEADER_SIGNATURE]):
        raise SignatureError("invalid signature")

    if nonces is not None and not nonces.check_and_remember(values[HEADER_NONCE]):
        raise SignatureError("replayed nonce")
    return app_id