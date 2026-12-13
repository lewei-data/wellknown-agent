#!/usr/bin/env python3
"""wellknown-agent：同心元智能体（well known agent）前端与 agent 发现服务。

只依赖 Python 标准库。生产入口：https://ai.boraydata.com/agent/
"""

import argparse
import json
import mimetypes
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urlparse

ROOT = Path(__file__).resolve().parent
VERSION = "0.2.0"

CONFIG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
ASSETS = ROOT / CONFIG.get("assets_dir", "assets")
DIST = ROOT / CONFIG.get("dist_dir", "frontend/dist")
SPA_INDEX = DIST / "index.html"
SPA_LOGIN_PATH = CONFIG.get("spa_login_path", "/agent/login")
LOCALE_STORAGE_KEY = CONFIG.get("locale_storage_key", "locale")

# 与前端 i18n 保持一致：frontend/src/i18n/index.ts 的 SUPPORTED_MAIN_LOCALES
SUPPORTED_LOCALES = (
    "zh-CN",
    "zh-TW",
    "en-US",
    "ru-RU",
    "ko-KR",
    "ja-JP",
    "fr-FR",
    "de-DE",
    "es-ES",
    "pt-BR",
    "ar-SA",
)
LANG_PARAMS = ("lang", "language", "locale")

# 静态资源 Content-Type 覆盖（mimetypes 对 .js/.mjs 的判断不稳定）
MIME_OVERRIDES = {
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".wasm": "application/wasm",
    ".map": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
    ".ico": "image/x-icon",
}

# 路径 -> (资产文件, Content-Type)
ASSET_ROUTES = {
    "/.well-known/agent-card.json": ("agent-card.json", "application/json; charset=utf-8"),
    "/.well-known/agent.json": ("agent-card.json", "application/json; charset=utf-8"),
    "/agent-card.json": ("agent-card.json", "application/json; charset=utf-8"),
    "/.well-known/llms.txt": ("llms.txt", "text/plain; charset=utf-8"),
    "/llms.txt": ("llms.txt", "text/plain; charset=utf-8"),
    "/robots.txt": ("robots.txt", "text/plain; charset=utf-8"),
    "/sitemap.xml": ("sitemap.xml", "application/xml; charset=utf-8"),
}

INDEX = {
    "service": "wellknown-agent",
    "version": VERSION,
    "status": "live",
    "subject": CONFIG["subject"],
    "public_base": CONFIG["public_base"],
    "documents": {
        "/.well-known/agent-card.json": "agent-card.json",
        "/.well-known/agent.json": "agent-card.json（兼容旧路径）",
        "/llms.txt": "llms.txt",
        "/.well-known/llms.txt": "llms.txt",
        "/robots.txt": "robots.txt",
        "/sitemap.xml": "sitemap.xml",
    },
    "health": "/healthz",
    "page_entry": "/ → 前端页面（Accept 含 text/html）",
    "api_entry": "/ → 本 JSON（Accept 不含 text/html）",
    "login_redirect": "/?lang=<zh-CN|zh-TW|en-US|ru-RU|ko-KR|ja-JP> → 设置 locale 后打开 /agent/login",
}


def normalize_locale(raw: str) -> str | None:
    """把外部语言参数归一化为 WellKnown 支持的 locale；不认识则返回 None。"""
    value = raw.strip().replace("_", "-")
    if not value:
        return None
    if value in SUPPORTED_LOCALES:
        return value
    low = value.lower()
    if low in ("zh-tw", "zh-hk", "zh-mo") or low.startswith("zh-hant"):
        return "zh-TW"
    if low.startswith("zh"):
        return "zh-CN"
    if low.startswith("en"):
        return "en-US"
    if low.startswith("ru"):
        return "ru-RU"
    if low.startswith("ko"):
        return "ko-KR"
    if low.startswith("ja"):
        return "ja-JP"
    if low.startswith("fr"):
        return "fr-FR"
    if low.startswith("de"):
        return "de-DE"
    if low.startswith("es"):
        return "es-ES"
    if low.startswith("pt"):
        return "pt-BR"
    if low.startswith("ar"):
        return "ar-SA"
    return None


def resolve_locale(query: str) -> str | None:
    """从查询串里解析语言参数，支持 lang / language / locale 三种键名（键名不区分大小写）。"""
    params = {k.lower(): v for k, v in parse_qs(query, keep_blank_values=False).items()}
    for key in LANG_PARAMS:
        for raw in params.get(key, []):
            locale = normalize_locale(raw)
            if locale:
                return locale
    return None


PUBLIC_PATH_PREFIX = urlparse(CONFIG.get("public_base", "")).path.rstrip("/")


def public_url(path: str) -> str:
    """把内部路径还原成带 /agent 前缀的公网地址。"""
    if not path.startswith("/"):
        path = "/" + path
    return (PUBLIC_PATH_PREFIX + path) or "/"


def strip_lang_params(parsed) -> str:
    """去掉 lang/language/locale，保留其余查询参数。"""
    pairs = [
        (key, value)
        for key, values in parse_qs(parsed.query, keep_blank_values=True).items()
        if key.lower() not in LANG_PARAMS
        for value in values
    ]
    query = urlencode(pairs)
    return parsed.path + (f"?{query}" if query else "")


def login_page(locale: str, target_path: str | None = None) -> bytes:
    """同源写入 locale 偏好后，打开指定页面（默认登录页）。"""
    key = json.dumps(LOCALE_STORAGE_KEY)
    value = json.dumps(locale)
    target_url = target_path or SPA_LOGIN_PATH
    target = json.dumps(target_url)
    return f"""<!doctype html>
<html lang="{locale}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>正在打开页面…</title>
</head>
<body>
<p>正在以 <strong>{locale}</strong> 打开页面…</p>
<p><a href="{target_url}">如果没有自动跳转，请点击这里</a></p>
<script>
try {{ localStorage.setItem({key}, {value}); }} catch (e) {{}}
location.replace({target});
</script>
</body>
</html>
""".encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    server_version = f"wellknown-agent/{VERSION}"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(
        self, status: int, body: bytes, ctype: str, cache: str = "no-cache", vary: str | None = None
    ):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        if vary:
            self.send_header("Vary", vary)
        # agent 发现文件允许跨域读取
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _redirect(self, location: str, status: int = 302):
        self.send_response(status)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Vary", "Accept")
        self.end_headers()

    def _wants_html(self) -> bool:
        """浏览器页面跳转（Accept 含 text/html）走页面，API 客户端返回 JSON。"""
        return "text/html" in (self.headers.get("Accept") or "").lower()

    def _json(self, obj, status: int = 200):
        data = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
        self._send(status, data, "application/json; charset=utf-8")

    def _static_file(self, url_path: str) -> Path | None:
        """把 URL 路径解析到 dist 内的文件，阻断目录穿越。"""
        rel = unquote(url_path).lstrip("/")
        if not rel:
            rel = "index.html"
        elif rel.endswith("/"):
            rel += "index.html"
        try:
            target = (DIST / rel).resolve()
            target.relative_to(DIST.resolve())
        except (ValueError, OSError):
            return None
        return target if target.is_file() else None

    def _serve_file(self, file: Path, cache: str = "no-cache"):
        ctype = MIME_OVERRIDES.get(file.suffix.lower()) or mimetypes.guess_type(file.name)[0]
        self._send(200, file.read_bytes(), ctype or "application/octet-stream", cache=cache)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if len(path) > 1:
            path = path.rstrip("/")

        if path in ("", "/") and not self._wants_html():
            # API 形式（Accept 不含 text/html）：返回发现索引 JSON
            return self._json(INDEX)

        if path == "/healthz":
            return self._json(
                {"ok": True, "service": "wellknown-agent", "version": VERSION}
            )

        # 任意页面路由带 lang 参数：先写同源 locale，再回到去掉参数的同一路径。
        # 只处理无扩展名的页面路径，避免干扰 llms.txt / robots.txt / 静态资源。
        last_segment = parsed.path.rstrip("/").rsplit("/", 1)[-1]
        if self._wants_html() and "." not in last_segment:
            locale = resolve_locale(parsed.query)
            if locale:
                target = public_url(strip_lang_params(parsed))
                return self._send(
                    200,
                    login_page(locale, target),
                    "text/html; charset=utf-8",
                    cache="no-store",
                    vary="Accept",
                )

        route = ASSET_ROUTES.get(path)
        if route is not None:
            name, ctype = route
            try:
                data = (ASSETS / name).read_bytes()
            except FileNotFoundError:
                return self._json(
                    {"ok": False, "error": f"asset missing: {name}"}, status=503
                )
            return self._send(200, data, ctype)

        # 前端静态资源（assets / docs / pdfjs / config.js 等）
        static = self._static_file(parsed.path)
        if static is not None:
            cache = (
                "public, max-age=31536000, immutable"
                if parsed.path.startswith("/assets/")
                else "no-cache"
            )
            return self._serve_file(static, cache=cache)

        # SPA fallback：无扩展名的前端路由统一回 index.html
        last = parsed.path.rstrip("/").rsplit("/", 1)[-1]
        if self._wants_html() and "." not in last:
            return self._serve_file(SPA_INDEX, cache="no-cache")

        return self._json(
            {"ok": False, "error": "not found", "path": path}, status=404
        )


def main():
    ap = argparse.ArgumentParser(description="wellknown-agent service")
    ap.add_argument("--host", default=CONFIG.get("host", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(CONFIG.get("port", 9140)))
    args = ap.parse_args()

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    httpd.daemon_threads = True
    print(
        f"wellknown-agent {VERSION} on http://{args.host}:{args.port} "
        f"· subject={CONFIG['subject']}",
        flush=True,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
