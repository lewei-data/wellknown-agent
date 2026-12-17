"""WellKnown Cloud 文档解析（对应应用侧 /api/v1/doc/reader 异步协议）。

协议：
  POST /api/v1/doc/reader            -> 202 {"task_id","status","message","created_at"}
  GET  /api/v1/doc/reader/<task_id>  -> {"task_id","status","message","progress","result","error","created_at","updated_at"}

解析路径：
  1) 配置了 docreader.upstream_url 时，交给现有 docreader HTTP 服务（POST <url>/read，同步返回）；
  2) 否则使用内置解析器（纯标准库）：md/txt/json/csv/html、docx、pptx、xlsx；pdf 需要可选依赖 pypdf。

任务状态落库（wk_cloud_doc_tasks）；原始上传内容只驻留内存队列，进程重启后未完成任务会被
标记为 failed，由调用方重试。
"""

from __future__ import annotations

import base64
import binascii
import datetime as dt
import html as html_lib
import io
import json
import logging
import queue
import re
import threading
import time
import urllib.request
import uuid
import zipfile
from html.parser import HTMLParser
from typing import Any, Callable

from .store import CloudStoreBase, utc_now_str

log = logging.getLogger("wkcloud.docreader")

TEXT_TYPES = {
    "md", "markdown", "txt", "text", "json", "csv", "tsv", "log", "yaml", "yml", "xml", "toml", "ini", "cfg",
}
HTML_TYPES = {"html", "htm"}
OFFICE_XML_TYPES = {"docx", "pptx", "xlsx"}
SUPPORTED_TYPES = TEXT_TYPES | HTML_TYPES | OFFICE_XML_TYPES | {"pdf"}


class ParseError(Exception):
    pass


def _ext_of(file_name: str, file_type: str) -> str:
    ft = (file_type or "").strip().lower().lstrip(".")
    if ft:
        return ft
    name = (file_name or "").strip().lower()
    if "." in name:
        return name.rsplit(".", 1)[-1]
    return ""


class _HTMLTextExtractor(HTMLParser):
    BLOCK_TAGS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs):  # noqa: ANN001
        if tag in ("script", "style", "noscript"):
            self._skip += 1
        elif tag in self.BLOCK_TAGS:
            if tag.startswith("h") and tag[1:].isdigit():
                self._parts.append("\n" + "#" * int(tag[1:]) + " ")
            elif tag == "li":
                self._parts.append("\n- ")
            else:
                self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1)

    def handle_data(self, data: str) -> None:
        if self._skip == 0 and data:
            self._parts.append(data)

    def markdown(self) -> str:
        text = "".join(self._parts)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip() + "\n"


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _parse_html(data: bytes) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(_decode_text(data))
    parser.close()
    return parser.markdown()


def _zip_xml_text(data: bytes, member_pattern: str, text_tag_pattern: str) -> list[str]:
    out: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = sorted(n for n in zf.namelist() if re.match(member_pattern, n))
        for name in names:
            xml = zf.read(name).decode("utf-8", errors="replace")
            chunks = re.findall(text_tag_pattern, xml, flags=re.DOTALL)
            text = "".join(html_lib.unescape(c) for c in chunks).strip()
            if text:
                out.append(text)
    return out


def _parse_docx(data: bytes) -> str:
    paragraphs: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
    for para in re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.DOTALL):
        texts = re.findall(r"<w:t[^>]*>(.*?)</w:t>", para, flags=re.DOTALL)
        line = html_lib.unescape("".join(texts)).strip()
        paragraphs.append(line)
    return "\n\n".join(p for p in paragraphs if p) + "\n"


def _parse_pptx(data: bytes) -> str:
    slides = _zip_xml_text(data, r"ppt/slides/slide\d+\.xml$", r"<a:t[^>]*>(.*?)</a:t>")
    return "\n\n".join(f"## Slide {i + 1}\n\n{s}" for i, s in enumerate(slides)) + ("\n" if slides else "")


def _parse_xlsx(data: bytes) -> str:
    shared: list[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if "xl/sharedStrings.xml" in zf.namelist():
                sx = zf.read("xl/sharedStrings.xml").decode("utf-8", errors="replace")
                for si in re.findall(r"<si>(.*?)</si>", sx, flags=re.DOTALL):
                    shared.append(html_lib.unescape("".join(re.findall(r"<t[^>]*>(.*?)</t>", si, flags=re.DOTALL))))
            sheets = sorted(n for n in zf.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
            blocks: list[str] = []
            for idx, name in enumerate(sheets):
                xml = zf.read(name).decode("utf-8", errors="replace")
                lines: list[str] = []
                for row_xml in re.findall(r"<row[^>]*>(.*?)</row>", xml, flags=re.DOTALL):
                    cells: list[str] = []
                    for attrs, inner in re.findall(r"<c([^>]*)>(.*?)</c>", row_xml, flags=re.DOTALL):
                        is_str = 't="s"' in attrs
                        v_match = re.search(r"<v>(.*?)</v>", inner, flags=re.DOTALL)
                        if is_str and v_match:
                            try:
                                cells.append(shared[int(v_match.group(1))])
                            except (ValueError, IndexError):
                                cells.append("")
                        elif v_match:
                            cells.append(html_lib.unescape(v_match.group(1)))
                        else:
                            inline = re.findall(r"<t[^>]*>(.*?)</t>", inner, flags=re.DOTALL)
                            cells.append(html_lib.unescape("".join(inline)))
                    if any(c.strip() for c in cells):
                        lines.append("| " + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in cells) + " |")
                if lines:
                    blocks.append(f"## Sheet {idx + 1}\n\n" + "\n".join(lines))
            return "\n\n".join(blocks) + ("\n" if blocks else "")
    except zipfile.BadZipFile as exc:
        raise ParseError("invalid xlsx file") from exc


def _parse_pdf(data: bytes) -> str:
    try:
        from pypdf import PdfReader  # type: ignore
    except ImportError as exc:
        raise ParseError("pdf parsing requires docreader.upstream_url or the optional pypdf package") from exc
    reader = PdfReader(io.BytesIO(data))
    pages = []
    for i, page in enumerate(reader.pages):
        text = (page.extract_text() or "").strip()
        if text:
            pages.append(f"## Page {i + 1}\n\n{text}")
    return "\n\n".join(pages) + ("\n" if pages else "")


def parse_content(file_name: str, file_type: str, data: bytes) -> str:
    """内置解析器：返回 Markdown 正文。"""
    ftype = _ext_of(file_name, file_type)
    if ftype in TEXT_TYPES:
        return _decode_text(data)
    if ftype in HTML_TYPES:
        return _parse_html(data)
    if ftype == "docx":
        try:
            return _parse_docx(data)
        except (zipfile.BadZipFile, KeyError) as exc:
            raise ParseError("invalid docx file") from exc
    if ftype == "pptx":
        try:
            return _parse_pptx(data)
        except zipfile.BadZipFile as exc:
            raise ParseError("invalid pptx file") from exc
    if ftype == "xlsx":
        return _parse_xlsx(data)
    if ftype == "pdf":
        return _parse_pdf(data)
    raise ParseError(f"unsupported file type: {ftype or '(unknown)'}")


def _fetch_url(url: str, timeout: int, max_bytes: int) -> bytes:
    if not re.match(r"^https?://", url or "", flags=re.IGNORECASE):
        raise ParseError("only http(s) URLs are supported")
    req = urllib.request.Request(url, headers={"User-Agent": "WellKnownCloud/0.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - 限定 http(s)
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ParseError("remote file exceeds max_url_bytes")
    return data


def _parse_dt(value: Any) -> dt.datetime | None:
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    if not value:
        return None
    text = str(value).replace("T", " ").rstrip("Z")
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return dt.datetime.strptime(text[:26], fmt).replace(tzinfo=dt.timezone.utc)
        except ValueError:
            continue
    return None


def _unix(ts: Any) -> int:
    parsed = _parse_dt(ts)
    return int(parsed.timestamp()) if parsed else 0


class DocReaderService:
    def __init__(
        self,
        cfg: dict[str, Any],
        store: CloudStoreBase,
        fetcher: Callable[..., bytes] | None = None,
    ):
        dcfg = cfg.get("docreader", {}) or {}
        self.cfg = dcfg
        self.store = store
        self.max_file_bytes = int(dcfg.get("max_file_bytes", 200 * 1024 * 1024))
        self.max_url_bytes = int(dcfg.get("max_url_bytes", 100 * 1024 * 1024))
        self.url_timeout = int(dcfg.get("url_fetch_timeout_seconds", 60))
        self.upstream_url = str(dcfg.get("upstream_url") or "").rstrip("/")
        self.upstream_timeout = int(dcfg.get("upstream_timeout_seconds", 900))
        self.workers = max(1, int(dcfg.get("workers", 2)))
        self._fetcher = fetcher or _fetch_url
        self._queue: queue.Queue[str] = queue.Queue()
        self._payloads: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    # ---- 生命周期 ----
    def start(self) -> None:
        self._recover()
        for i in range(self.workers):
            t = threading.Thread(target=self._worker_loop, name=f"wkcloud-docreader-{i}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()

    def _recover(self) -> None:
        # 重启后内存里的上传内容已丢失：把残留的 pending/processing 任务标记为 failed。
        for status in ("pending", "processing"):
            try:
                tasks = self.store.list_tasks_by_status(status)
            except Exception:  # noqa: BLE001
                log.exception("recover doc tasks failed")
                return
            for task in tasks:
                if task["task_id"] in self._payloads:
                    self._queue.put(task["task_id"])
                    continue
                task["status"] = "failed"
                task["error_message"] = "task interrupted by service restart, please resubmit"
                task["updated_at"] = utc_now_str()
                try:
                    self.store.update_task(task)
                except Exception:  # noqa: BLE001
                    log.exception("mark stale task failed: %s", task["task_id"])

    # ---- API ----
    def submit(self, app_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("request body must be a JSON object")
        file_content = payload.get("file_content")
        url = (payload.get("url") or "").strip()
        if not file_content and not url:
            raise ValueError("file_content or url is required")
        if file_content:
            est = len(file_content) * 3 // 4
            if est > self.max_file_bytes:
                raise ValueError("file_content exceeds max_file_bytes")
        now = utc_now_str()
        task_id = uuid.uuid4().hex
        task = {
            "task_id": task_id,
            "app_id": app_id,
            "status": "pending",
            "file_name": str(payload.get("file_name") or "")[:255],
            "file_type": str(payload.get("file_type") or "")[:32],
            "progress": 0.0,
            "result_json": None,
            "error_message": "",
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            self._payloads[task_id] = payload
        self.store.create_task(task)
        self._queue.put(task_id)
        return {
            "task_id": task_id,
            "status": "pending",
            "message": "",
            "created_at": _unix(now),
        }

    def get_task(self, task_id: str, app_id: str) -> dict[str, Any] | None:
        task = self.store.get_task(task_id)
        if not task or task.get("app_id") != app_id:
            return None
        result = None
        if task.get("result_json"):
            try:
                result = json.loads(task["result_json"])
            except (TypeError, ValueError):
                result = None
        return {
            "task_id": task["task_id"],
            "status": task.get("status") or "pending",
            "message": "",
            "progress": float(task.get("progress") or 0.0),
            "result": result,
            "error": task.get("error_message") or "",
            "created_at": _unix(task.get("created_at")),
            "updated_at": _unix(task.get("updated_at")),
        }

    # ---- 执行 ----
    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                task_id = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.process_task(task_id)
            except Exception:  # noqa: BLE001
                log.exception("process doc task failed: %s", task_id)
            finally:
                self._queue.task_done()

    def process_task(self, task_id: str) -> None:
        task = self.store.get_task(task_id)
        if not task or task.get("status") == "completed":
            return
        started = time.time()
        task["status"] = "processing"
        task["progress"] = 0.1
        task["updated_at"] = utc_now_str()
        self.store.update_task(task)
        try:
            payload = self._payloads.get(task_id)
            if payload is None:
                raise ParseError("task payload missing (service restarted), please resubmit")
            result = self._parse_payload(payload)
            task["status"] = "completed"
            task["progress"] = 1.0
            task["result_json"] = json.dumps(result, ensure_ascii=False)
            task["error_message"] = ""
            self._record_usage(task, 200, started)
        except Exception as exc:  # noqa: BLE001
            log.warning("doc task %s failed: %s", task_id, exc)
            task["status"] = "failed"
            task["error_message"] = str(exc)[:4000]
            self._record_usage(task, 500, started)
        finally:
            self._payloads.pop(task_id, None)
            task["updated_at"] = utc_now_str()
        self.store.update_task(task)

    def _parse_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.upstream_url:
            return self._parse_via_upstream(payload)
        file_name = str(payload.get("file_name") or "")
        file_type = str(payload.get("file_type") or "")
        raw = payload.get("file_content")
        if raw:
            try:
                data = base64.b64decode(raw, validate=False)
            except (binascii.Error, ValueError) as exc:
                raise ParseError("invalid base64 file_content") from exc
        else:
            data = self._fetcher(
                str(payload.get("url") or ""), self.url_timeout, self.max_url_bytes
            )
        if not data:
            raise ParseError("empty document")
        if len(data) > self.max_file_bytes:
            raise ParseError("document exceeds max_file_bytes")
        markdown = parse_content(file_name, file_type, data)
        return {
            "markdown_content": markdown,
            "metadata": {"parser": "wkcloud-local", "file_type": _ext_of(file_name, file_type)},
        }

    def _parse_via_upstream(self, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.upstream_url + "/read",
            data=body,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.upstream_timeout) as resp:  # noqa: S310
                resp_body = resp.read()
        except Exception as exc:  # noqa: BLE001
            raise ParseError(f"upstream docreader failed: {exc}") from exc
        try:
            result = json.loads(resp_body.decode("utf-8"))
        except ValueError as exc:
            raise ParseError("upstream docreader returned invalid JSON") from exc
        if not isinstance(result, dict):
            raise ParseError("upstream docreader returned unexpected payload")
        if result.get("error"):
            raise ParseError(str(result["error"]))
        return result

    def _record_usage(self, task: dict[str, Any], status_code: int, started: float) -> None:
        try:
            self.store.record_usage(
                {
                    "usage_id": uuid.uuid4().hex,
                    "app_id": task.get("app_id"),
                    "capability": "docreader",
                    "model_name": task.get("file_type") or "",
                    "status_code": status_code,
                    "latency_ms": int((time.time() - started) * 1000),
                    "error_message": (task.get("error_message") or "")[:240],
                    "created_at": utc_now_str(),
                }
            )
        except Exception:  # noqa: BLE001 - 记录失败不影响任务结果
            log.exception("record docreader usage failed")