"""HTTP 探针：条件请求、错误分类、限长读取。"""
from __future__ import annotations

import socket
import ssl
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from . import config

CTX = ssl.create_default_context()
# 少数站点证书链不全，属于可观测事实而非程序错误，记录为 tls 后跳过
CTX.check_hostname = True


@dataclass
class Resp:
    url: str
    status: int = 0
    body: bytes = b""
    headers: dict = field(default_factory=dict)
    final_url: str = ""
    ttfb_ms: int = 0
    total_ms: int = 0
    err: str | None = None
    truncated: bool = False


def _classify(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        return ""
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, ssl.SSLCertVerificationError):
            return "tls"
        if isinstance(reason, ssl.SSLError):
            return "tls"
        if isinstance(reason, socket.gaierror):
            return "dns"
        if isinstance(reason, (socket.timeout, TimeoutError)):
            return "timeout"
        text = str(reason).upper()
        if "CERTIFICATE" in text or "SSL" in text:
            return "tls"
        if "NAME OR SERVICE" in text or "RESOLVE" in text or "GETADDRINFO" in text:
            return "dns"
        if "TIMED OUT" in text:
            return "timeout"
        return "conn"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "timeout"
    if isinstance(exc, ConnectionError):
        return "conn"
    return "other"


def get(url: str, cap: int, etag: str | None = None, last_modified: str | None = None,
        timeout: float = 8.0, retries: int = 1, accept: str | None = None) -> Resp:
    headers = {
        "User-Agent": config.UA,
        "Accept": accept or config.ACCEPT,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Connection": "close",
    }
    if etag:
        headers["If-None-Match"] = etag
    elif last_modified:
        headers["If-Modified-Since"] = last_modified

    last: Resp | None = None
    for attempt in range(retries + 1):
        rec = Resp(url=url)
        req = urllib.request.Request(url, headers=headers, method="GET")
        t0 = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=CTX) as r:
                rec.ttfb_ms = int((time.perf_counter() - t0) * 1000)
                rec.status = r.status
                rec.final_url = r.geturl()
                rec.headers = {k.lower(): v for k, v in r.headers.items()}
                raw = r.read(cap + 1)
                if len(raw) > cap:
                    raw, rec.truncated = raw[:cap], True
                rec.body = raw
        except urllib.error.HTTPError as e:
            rec.ttfb_ms = int((time.perf_counter() - t0) * 1000)
            rec.status = e.code
            rec.final_url = url
            rec.headers = {k.lower(): v for k, v in (e.headers or {}).items()}
            try:
                raw = e.read(min(cap, 8192) + 1)   # 4xx/5xx 的 body 不参与打分，只留一点做诊断
                rec.body = raw[:8192]
            except Exception:
                rec.body = b""
            if e.code == 429 or e.code >= 500:
                rec.err = "http_5xx" if e.code >= 500 else "http_429"
            else:
                rec.err = None       # 4xx 是站点的真实回应，不算探测失败
        except Exception as e:       # noqa: BLE001
            rec.ttfb_ms = int((time.perf_counter() - t0) * 1000)
            rec.err = _classify(e) or "other"
            rec.status = 0
            last = rec
            if rec.err in ("timeout", "conn") and attempt < retries:
                time.sleep(0.4 * (attempt + 1))
                continue
            rec.total_ms = int((time.perf_counter() - t0) * 1000)
            return rec
        rec.total_ms = int((time.perf_counter() - t0) * 1000)
        return rec
    return last or Resp(url=url, err="other")
