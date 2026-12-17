#!/usr/bin/env python3
"""WellKnown Cloud（cloud/）的单元与端到端测试（标准库 unittest）。

运行：python -m unittest tests.test_wkcloud -v
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import pathlib
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "cloud"))

from wkcloud import signing  # noqa: E402
from wkcloud.app import CloudApp, create_server  # noqa: E402
from wkcloud.config import load_config  # noqa: E402
from wkcloud.docreader import DocReaderService, ParseError, parse_content  # noqa: E402
from wkcloud.model_proxy import replace_model_name  # noqa: E402
from wkcloud.store import MemoryStore, new_id, utc_now_str  # noqa: E402
from wkcloud.syncing import (  # noqa: E402
    Column,
    SyncEngine,
    SyncError,
    SyncTarget,  # noqa: F401 - 供类型提示/扩展使用
    build_create_table_ddl,
    build_full_select,
    build_incremental_select,
    to_rpdsql_value,
    to_state_value,
)


def _base_cfg() -> dict:
    return {
        "server": {"host": "127.0.0.1", "port": 0, "max_body_bytes": 1024 * 1024, "request_timeout_seconds": 10},
        "admin": {"token": "admin-secret-token"},
        "storage": {"driver": "memory", "auto_migrate": True},
        "rpdsql_cluster": {"aggregator": {"host": "127.0.0.1", "port": 13316}, "leaves": [], "database": "wkcloud"},
        "signing": {"clock_skew_seconds": 300, "nonce_ttl_seconds": 600},
        "models": {},
        "docreader": {"workers": 1, "max_file_bytes": 1024 * 1024, "max_url_bytes": 1024 * 1024},
        "sync": {"enabled": False, "source": {"dsn": ""}},
    }


class SigningTests(unittest.TestCase):
    def test_sign_matches_reference_formula_and_verifies(self):
        headers = signing.sign("wk_app", "wks_secret", "req-1", '{"model":"x"}', timestamp="1700000000", nonce="abc123")
        # 独立按规范重算
        params = {
            "x-appid": "wk_app",
            "x-api-key": "wks_secret",
            "x-request-id": "req-1",
            "x-timestamp": "1700000000",
            "x-nonce": "abc123",
            "body": hashlib.md5(b'{"model":"x"}').hexdigest(),
        }
        canonical = "&".join(f"{k}={params[k]}" for k in sorted(params))
        self.assertEqual(headers[signing.HEADER_SIGNATURE], hashlib.md5(canonical.encode()).hexdigest())

        app_id = signing.verify(
            headers,
            b'{"model":"x"}',
            lambda a: "wks_secret" if a == "wk_app" else None,
            clock_skew_seconds=300,
            now=1700000000,
        )
        self.assertEqual(app_id, "wk_app")

    def test_empty_body_is_signed_as_empty_object(self):
        headers = signing.sign("wk_app", "sec", "req-2", "", timestamp="1700000000", nonce="n1")
        self.assertEqual(
            signing.verify(headers, b"", lambda a: "sec", clock_skew_seconds=300, now=1700000000), "wk_app"
        )
        self.assertEqual(
            signing.verify(headers, b"{}", lambda a: "sec", clock_skew_seconds=300, now=1700000000), "wk_app"
        )

    def test_tampered_body_or_secret_rejected(self):
        headers = signing.sign("wk_app", "sec", "req-3", '{"a":1}', timestamp="1700000000", nonce="n2")
        with self.assertRaises(signing.SignatureError):
            signing.verify(headers, b'{"a":2}', lambda a: "sec", now=1700000000)
        with self.assertRaises(signing.SignatureError):
            signing.verify(headers, b'{"a":1}', lambda a: "other", now=1700000000)
        with self.assertRaises(signing.SignatureError):
            signing.verify(headers, b'{"a":1}', lambda a: None, now=1700000000)

    def test_expired_timestamp_and_replay_rejected(self):
        headers = signing.sign("wk_app", "sec", "req-4", "{}", timestamp="1700000000", nonce="n3")
        with self.assertRaises(signing.SignatureError):
            signing.verify(headers, b"{}", lambda a: "sec", clock_skew_seconds=60, now=1700001000)
        cache = signing.NonceCache(600)
        self.assertEqual(signing.verify(headers, b"{}", lambda a: "sec", nonces=cache, now=1700000000), "wk_app")
        with self.assertRaises(signing.SignatureError):
            signing.verify(headers, b"{}", lambda a: "sec", nonces=cache, now=1700000000)

    def test_missing_headers(self):
        with self.assertRaises(signing.SignatureError) as ctx:
            signing.verify({}, b"{}", lambda a: "sec")
        self.assertEqual(ctx.exception.status, 401)


class ConfigTests(unittest.TestCase):
    def test_env_overrides_cluster_and_sync(self):
        import os

        old = dict(os.environ)
        try:
            os.environ["WKCLOUD_RPDSQL_HOST"] = "10.0.0.9"
            os.environ["WKCLOUD_RPDSQL_PORT"] = "23306"
            os.environ["WKCLOUD_RPDSQL_PASSWORD"] = "pw"
            os.environ["WKCLOUD_SYNC_PG_DSN"] = "postgresql://u:p@h:5432/db"
            os.environ["WKCLOUD_SYNC_ENABLED"] = "true"
            cfg = load_config(pathlib.Path("/nonexistent/wkcloud.json"))
        finally:
            os.environ.clear()
            os.environ.update(old)
        self.assertEqual(cfg["rpdsql_cluster"]["aggregator"]["host"], "10.0.0.9")
        self.assertEqual(cfg["rpdsql_cluster"]["aggregator"]["port"], 23306)
        self.assertEqual(cfg["rpdsql_cluster"]["password"], "pw")
        self.assertEqual(cfg["sync"]["source"]["dsn"], "postgresql://u:p@h:5432/db")
        self.assertTrue(cfg["sync"]["enabled"])


class StoreTests(unittest.TestCase):
    def test_memory_store_roundtrip(self):
        store = MemoryStore()
        self.assertIn("wk_cloud_apps", store.ensure_schema())
        self.assertEqual(store.ensure_schema(), [])
        now = utc_now_str()
        store.upsert_app(
            {"app_id": "a1", "app_secret": "s1", "app_name": "demo", "status": "active", "created_at": now, "updated_at": now}
        )
        self.assertEqual(store.get_app("a1")["app_secret"], "s1")
        store.delete_app("a1")
        self.assertIsNone(store.get_app("a1"))
        self.assertTrue(new_id("wk").startswith("wk_"))


class SqlLiteralTests(unittest.TestCase):
    """RPDSQL 5.0.2 不认 MySQL 反斜杠转义，参数必须用标准 SQL 单引号双写渲染。"""

    def test_quote_and_backslash_are_standard_sql(self):
        from wkcloud.store import render_sql, sql_literal

        self.assertEqual(sql_literal("lwf's Workspace"), "'lwf''s Workspace'")
        self.assertEqual(sql_literal("back\\slash"), "'back\\slash'")
        self.assertEqual(sql_literal("a\\'b"), "'a\\''b'")
        self.assertEqual(sql_literal(None), "NULL")
        self.assertEqual(sql_literal(True), "1")
        self.assertEqual(sql_literal(42), "42")
        self.assertEqual(sql_literal(dt.datetime(2026, 12, 18, 1, 2, 3, 456)), "'2026-12-18 01:02:03.000456'")
        self.assertEqual(
            render_sql(
                "INSERT INTO t (a, b, c, d) VALUES (%s, %s, %s, %s)",
                ("lwf's", None, 7, 100.0),
            ),
            "INSERT INTO t (a, b, c, d) VALUES ('lwf''s', NULL, 7, 100.0)",
        )
        self.assertEqual(render_sql("SELECT 100 -- %%", ()), "SELECT 100 -- %")

    def test_placeholder_count_mismatch_raises(self):
        from wkcloud.store import render_sql

        with self.assertRaises(ValueError):
            render_sql("SELECT %s", ())
        with self.assertRaises(ValueError):
            render_sql("SELECT 1", (1,))

    def test_cursor_overrides_pymysql_mogrify(self):
        try:
            import pymysql.cursors  # noqa: F401
        except ImportError:
            self.skipTest("pymysql not installed")
        from wkcloud.store import _rpdsql_cursor_class

        cls = _rpdsql_cursor_class()
        # pymysql 1.1 的 execute() 实际调用 _mogrify，两个入口都必须被覆盖
        self.assertIn("_mogrify", vars(cls))
        self.assertIn("mogrify", vars(cls))
        self.assertIs(cls.mogrify, cls._mogrify)


class DocReaderTests(unittest.TestCase):
    def _service(self, **docreader_cfg) -> DocReaderService:
        cfg = _base_cfg()
        cfg["docreader"].update(docreader_cfg)
        return DocReaderService(cfg, MemoryStore())

    def test_markdown_task_completes(self):
        svc = self._service()
        task = svc.submit("app1", {"file_name": "readme.md", "file_type": "md", "file_content": base64.b64encode(b"# hi\n\n**cloud**").decode()})
        self.assertEqual(task["status"], "pending")
        svc.process_task(task["task_id"])
        got = svc.get_task(task["task_id"], "app1")
        self.assertEqual(got["status"], "completed")
        self.assertEqual(got["progress"], 1.0)
        self.assertIn("# hi", got["result"]["markdown_content"])
        self.assertIsNone(svc.get_task(task["task_id"], "other-app"))

    def test_unsupported_type_fails(self):
        svc = self._service()
        task = svc.submit("app1", {"file_name": "x.bin", "file_type": "bin", "file_content": base64.b64encode(b"\x00\x01").decode()})
        svc.process_task(task["task_id"])
        got = svc.get_task(task["task_id"], "app1")
        self.assertEqual(got["status"], "failed")
        self.assertIn("unsupported file type", got["error"])

    def test_submit_validation(self):
        svc = self._service()
        with self.assertRaises(ValueError):
            svc.submit("app1", {"file_name": "a.md"})
        with self.assertRaises(ValueError):
            svc.submit("app1", {"file_name": "a.md", "file_content": "A" * (2 * 1024 * 1024)})

    def test_docx_html_xlsx_parsers(self):
        # 最小 docx
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("word/document.xml", '<w:document><w:body><w:p><w:r><w:t>Hello 云文档</w:t></w:r></w:p></w:body></w:document>')
        self.assertIn("Hello 云文档", parse_content("a.docx", "", buf.getvalue()))

        html_md = parse_content("a.html", "html", b"<html><body><h1>Title</h1><script>x()</script><p>Body</p></body></html>")
        self.assertIn("# Title", html_md)
        self.assertIn("Body", html_md)
        self.assertNotIn("x()", html_md)

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("xl/sharedStrings.xml", "<sst><si><t>name</t></si><si><t>value</t></si></sst>")
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                '<worksheet><sheetData><row><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row></sheetData></worksheet>',
            )
        md = parse_content("a.xlsx", "xlsx", buf.getvalue())
        self.assertIn("| name | value |", md)

        with self.assertRaises(ParseError):
            parse_content("a.pdf", "pdf", b"%PDF-1.4")

    def test_upstream_docreader_delegation(self):
        result_payload = {"markdown_content": "# from upstream", "metadata": {"parser": "docreader"}}
        seen = {}

        class Stub(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                seen["path"] = self.path
                seen["body"] = json.loads(self.rfile.read(length))
                data = json.dumps(result_payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        stub = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        threading.Thread(target=stub.serve_forever, daemon=True).start()
        try:
            svc = self._service(upstream_url=f"http://127.0.0.1:{stub.server_address[1]}")
            task = svc.submit("app1", {"file_name": "a.pdf", "file_type": "pdf", "file_content": base64.b64encode(b"%PDF-1.4").decode()})
            svc.process_task(task["task_id"])
        finally:
            stub.shutdown()
            stub.server_close()
        got = svc.get_task(task["task_id"], "app1")
        self.assertEqual(got["status"], "completed")
        self.assertEqual(got["result"]["markdown_content"], "# from upstream")
        self.assertEqual(seen["path"], "/read")


class SyncEngineTests(unittest.TestCase):
    def setUp(self):
        self.columns = [
            Column("id", "uuid"),
            Column("tenant_name", "character varying", "varchar", char_len=64),
            Column("enabled", "boolean"),
            Column("tags", "jsonb"),
            Column("created_at", "timestamp with time zone"),
            Column("updated_at", "timestamp with time zone"),
        ]

    def test_type_mapping_and_ddl(self):
        ddl = build_create_table_ddl("tenants", self.columns, "id")
        self.assertEqual(
            ddl,
            "CREATE TABLE tenants (id VARCHAR(36), tenant_name VARCHAR(64), enabled TINYINT(1), "
            "tags LONGTEXT, created_at DATETIME(6), updated_at DATETIME(6), PRIMARY KEY (id))",
        )
        self.assertNotIn("`", ddl)

    def test_reserved_column_requires_rename(self):
        cols = [Column("id", "uuid"), Column("config", "jsonb")]
        with self.assertRaises(SyncError):
            build_create_table_ddl("tenants", cols, "id")
        ddl = build_create_table_ddl("tenants", cols, "id", renames={"config": "config_json"})
        self.assertIn("config_json LONGTEXT", ddl)

    def test_bad_identifier_rejected(self):
        with self.assertRaises(SyncError):
            build_create_table_ddl("Bad-Name", self.columns, "id")

    def test_select_sql_builders(self):
        pk = self.columns[0]
        wm = self.columns[-1]
        sql, params = build_full_select("tenants", self.columns, pk, None, 100)
        self.assertIn("ORDER BY id LIMIT %s", sql)
        self.assertEqual(params, [100])
        sql, params = build_full_select("tenants", self.columns, pk, "abc", 100)
        self.assertIn("WHERE id > %s::uuid ORDER BY id LIMIT %s", sql)
        self.assertEqual(params, ["abc", 100])
        sql, params = build_incremental_select("tenants", self.columns, wm, pk, None, 100, min_watermark="2026-01-01 00:00:00.000000")
        self.assertIn("updated_at >= %s::timestamptz", sql)
        self.assertEqual(params, ["2026-01-01 00:00:00.000000", 100])
        sql, params = build_incremental_select("tenants", self.columns, wm, pk, ("2026-01-01 00:00:00.000000", "abc"), 100)
        self.assertIn("(updated_at > %s::timestamptz OR (updated_at = %s::timestamptz AND id > %s::uuid))", sql)
        self.assertEqual(params, ["2026-01-01 00:00:00.000000", "2026-01-01 00:00:00.000000", "abc", 100])

    def test_value_conversion(self):
        now = dt.datetime(2026, 12, 18, 8, 0, 0, 123456, tzinfo=dt.timezone.utc)
        self.assertEqual(to_rpdsql_value(now), "2026-12-18 08:00:00.123456")
        self.assertEqual(to_rpdsql_value(True), 1)
        self.assertEqual(to_rpdsql_value({"a": 1}), '{"a": 1}')
        self.assertEqual(to_state_value(now), "2026-12-18 08:00:00.123456")

    # ---- 用 FakeSource/FakeTarget 跑引擎全流程 ----
    def _engine(self, source, target, store, **sync_overrides):
        cfg = _base_cfg()
        cfg["sync"].update({"tables": ["tenants"], "batch_size": 2, "delete_missing": True, "auto_create_tables": True})
        cfg["sync"].update(sync_overrides)
        return SyncEngine(cfg, source, target, store)

    def test_full_then_incremental_then_reconcile(self):
        t0 = dt.datetime(2026, 12, 1, 0, 0, 0)
        rows = {
            1: {"id": 1, "tenant_name": "alpha", "enabled": True, "tags": {"k": 1}, "created_at": t0, "updated_at": t0},
            2: {"id": 2, "tenant_name": "beta", "enabled": False, "tags": None, "created_at": t0, "updated_at": t0},
            3: {"id": 3, "tenant_name": "gamma", "enabled": True, "tags": None, "created_at": t0, "updated_at": t0},
        }
        cols = [
            Column("id", "integer"),
            Column("tenant_name", "character varying", "varchar", char_len=64),
            Column("enabled", "boolean"),
            Column("tags", "jsonb"),
            Column("created_at", "timestamp without time zone"),
            Column("updated_at", "timestamp without time zone"),
        ]
        source = FakeSource({"tenants": {"columns": cols, "pk": "id", "rows": rows}})
        target = FakeTarget()
        store = MemoryStore()
        engine = self._engine(source, target, store)

        res = engine.run_cycle()
        self.assertTrue(res[0].ok, res[0].error)
        self.assertEqual(res[0].mode, "full")
        self.assertEqual(res[0].rows, 3)
        self.assertEqual(target.count("tenants"), 3)
        self.assertEqual(target.rows["tenants"][1]["enabled"], 1)
        state = store.get_sync_state("tenants")
        self.assertEqual(state["status"], "ok")
        self.assertTrue(state["watermark"])

        # 全量后第一轮增量会幂等重读最大水位边界行（全量按主键排序，不一定停在最大水位）
        res = engine.sync_table("tenants")
        self.assertEqual(res.mode, "incremental")
        self.assertEqual(res.rows, 3)
        # 边界之后无变化 → 0 行
        res = engine.sync_table("tenants")
        self.assertEqual(res.mode, "incremental")
        self.assertEqual(res.rows, 0)

        # 更新 id=2、新增 id=4（同一水位）
        t1 = dt.datetime(2026, 12, 2, 0, 0, 0)
        rows[2] = dict(rows[2], tenant_name="beta-v2", updated_at=t1)
        rows[4] = {"id": 4, "tenant_name": "delta", "enabled": True, "tags": None, "created_at": t1, "updated_at": t1}
        res = engine.sync_table("tenants")
        self.assertEqual(res.mode, "incremental")
        self.assertEqual(res.rows, 2)
        self.assertEqual(target.rows["tenants"][2]["tenant_name"], "beta-v2")
        self.assertEqual(target.rows["tenants"][4]["tenant_name"], "delta")

        # 再增量：游标已是 (t1, 4)，无新行
        res = engine.sync_table("tenants")
        self.assertEqual(res.rows, 0)

        # 删除 id=1 → 强制全量 + 对账删除
        del rows[1]
        res = engine.sync_table("tenants", force_full=True)
        self.assertEqual(res.mode, "full")
        self.assertEqual(target.count("tenants"), 3)
        self.assertNotIn(1, target.rows["tenants"])

    def test_composite_pk_rejected(self):
        cols = [Column("a", "integer"), Column("b", "integer"), Column("updated_at", "timestamp without time zone")]
        source = FakeSource({"tenants": {"columns": cols, "pk": ["a", "b"], "rows": []}})
        engine = self._engine(source, FakeTarget(), MemoryStore())
        results = engine.run_cycle()
        self.assertFalse(results[0].ok)
        self.assertIn("单列主键", results[0].error)


class FakeSource:
    """极简 PG 源替身：按引擎生成的 SQL 形态分发。"""

    def __init__(self, tables: dict):
        self.tables = tables

    def columns(self, table):
        return list(self.tables.get(table, {}).get("columns", []))

    def primary_key(self, table):
        pk = self.tables[table]["pk"]
        return [pk] if isinstance(pk, str) else list(pk)

    def list_tables(self):
        return sorted(self.tables)

    @staticmethod
    def _coerce(sample, value):
        """模拟 PG 的显式类型转换（引擎传进来的游标/水位都是状态表里的字符串）。"""
        if isinstance(sample, bool):
            return value in (True, "true", "1", 1)
        if isinstance(sample, int) and not isinstance(sample, bool):
            return int(value)
        if isinstance(sample, float):
            return float(value)
        if isinstance(sample, dt.datetime) and isinstance(value, str):
            return dt.datetime.fromisoformat(value)
        return value

    def fetch_rows(self, sql, params):
        table = sql.split(" FROM ", 1)[1].split()[0]
        rows = list(self.tables[table]["rows"].values())
        limit = int(params[-1])
        if sql.startswith("SELECT id FROM"):
            if "WHERE id > %s" in sql:
                cursor = self._coerce(rows[0]["id"], params[0]) if rows else params[0]
                rows = [r for r in rows if r["id"] > cursor]
            return [{"id": r["id"]} for r in sorted(rows, key=lambda r: r["id"])[:limit]]
        if "ORDER BY updated_at, id" in sql:
            samples = [r["updated_at"] for r in rows if r["updated_at"] is not None]
            if "updated_at >= %s" in sql:
                wm = self._coerce(samples[0] if samples else params[0], params[0])
                cand = [r for r in rows if r["updated_at"] is not None and r["updated_at"] >= wm]
            elif "updated_at > %s" in sql and " AND id > %s" in sql:
                wm = self._coerce(samples[0] if samples else params[0], params[0])
                last_pk = self._coerce(rows[0]["id"] if rows else params[2], params[2])
                cand = [
                    r
                    for r in rows
                    if r["updated_at"] is not None
                    and (r["updated_at"] > wm or (r["updated_at"] == wm and r["id"] > last_pk))
                ]
            else:
                cand = [r for r in rows if r["updated_at"] is not None]
            return sorted(cand, key=lambda r: (r["updated_at"], r["id"]))[:limit]
        if "WHERE id > %s" in sql:
            cursor = self._coerce(rows[0]["id"], params[0]) if rows else params[0]
            rows = [r for r in rows if r["id"] > cursor]
        return sorted(rows, key=lambda r: r["id"])[:limit]


class FakeTarget:
    """RPDSQL 写端替身：内存里维护目标表（目标列已按重命名映射）。"""

    def __init__(self):
        self.rows: dict[str, dict] = {}
        self.tables: set[str] = set()
        self.ddls: list[str] = []

    def table_exists(self, table):
        return table in self.tables

    def create_table(self, ddl):
        self.ddls.append(ddl)
        table = ddl.split(" ", 2)[2].split("(", 1)[0].strip()
        self.tables.add(table)
        self.rows[table] = {}

    def replace_batch(self, table, source_columns, target_columns, pk_source, pk_target, rows):
        for row in rows:
            key = to_rpdsql_value(row[pk_source])
            self.rows[table][key] = {
                t: to_rpdsql_value(row[s]) for s, t in zip(source_columns, target_columns)
            }
        return len(rows)

    def fetch_pks(self, table, pk_col):
        return {str(k) for k in self.rows[table].keys()}

    def delete_by_pks(self, table, pk_col, pks):
        for pk in pks:
            for key in list(self.rows[table].keys()):
                if str(key) == pk:
                    self.rows[table].pop(key, None)
        return len(pks)

    def count(self, table):
        return len(self.rows.get(table, {}))


class CloudHTTPTests(unittest.TestCase):
    """端到端：真实起 WellKnown Cloud HTTP 服务 + 上游 stub，走签名请求全链路。"""

    def setUp(self):
        self.upstream_seen = {}

        class UpstreamStub(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                self.__class__.seen = {  # type: ignore[attr-defined]
                    "path": self.path,
                    "auth": self.headers.get("Authorization"),
                    "body": body.decode(),
                }
                if self.path.endswith("/chat/completions"):
                    data = b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\ndata: [DONE]\n\n'
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                payload = json.dumps({"object": "list", "data": [{"embedding": [0.1, 0.2], "index": 0}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamStub)
        self.upstream_seen = UpstreamStub  # type: ignore[assignment]
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()

        cfg = _base_cfg()
        base = f"http://127.0.0.1:{self.upstream.server_address[1]}"
        cfg["models"] = {
            "chat": {"upstream_url": base + "/g/tok/v1/chat/completions", "api_key": "up-key", "timeout_seconds": 10},
            "embedding": {"upstream_url": base + "/v1/embeddings", "api_key": "up-key", "timeout_seconds": 10},
            "rerank": {"upstream_url": "", "api_key": "", "timeout_seconds": 10},
            "vlm": {"upstream_url": "", "api_key": "", "timeout_seconds": 10},
        }
        self.store = MemoryStore()
        self.app = CloudApp(cfg, self.store)
        self.creds = self.app.create_app(app_id="wk_test", app_secret="wks_test_secret", app_name="e2e")
        self.server = create_server(cfg, self.app)
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.app.start()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.stop()
        self.upstream.shutdown()
        self.upstream.server_close()

    def _signed_request(self, method: str, path: str, body_json: str = "", app_id="wk_test", secret="wks_test_secret"):
        body = body_json.encode() if body_json else b""
        headers = signing.sign(app_id, secret, "req-" + str(time.time_ns()), body_json or "{}")
        req = urllib.request.Request(self.base_url + path, data=body if method == "POST" else None, method=method)
        for k, v in headers.items():
            req.add_header(k, v)
        if method == "POST":
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_healthz_and_signed_health(self):
        with urllib.request.urlopen(self.base_url + "/healthz", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
        status, body = self._signed_request("GET", "/api/v1/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["service"], "wellknown-cloud")

        # 未签名 401
        req = urllib.request.Request(self.base_url + "/api/v1/health")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 401)
        # 错误密钥 401
        status, _ = self._signed_request("GET", "/api/v1/health", secret="wrong")
        self.assertEqual(status, 401)

    def test_embeddings_proxy_passthrough(self):
        payload = json.dumps({"model": "text-embedding-3-small", "input": ["hello"]})
        status, body = self._signed_request("POST", "/api/v1/embeddings", payload)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["data"][0]["embedding"], [0.1, 0.2])
        seen = self.upstream_seen.seen
        self.assertEqual(seen["path"], "/v1/embeddings")
        self.assertEqual(seen["auth"], "Bearer up-key")
        # 记录已落库
        usage = self.store.usage_rows()
        self.assertEqual(usage[-1]["capability"], "embedding")
        self.assertEqual(usage[-1]["status_code"], 200)

    def test_chat_stream_proxy(self):
        payload = json.dumps({"model": "deepseek-chat", "stream": True, "messages": [{"role": "user", "content": "hi"}]})
        body = payload.encode()
        req = urllib.request.Request(self.base_url + "/api/v1/chat/completions", data=body, method="POST")
        for k, v in signing.sign("wk_test", "wks_test_secret", "req-stream", payload).items():
            req.add_header(k, v)
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=10) as resp:
            self.assertEqual(resp.status, 200)
            self.assertIn(b"data: [DONE]", resp.read())
            self.assertIn("text/event-stream", resp.headers.get("Content-Type", ""))
        self.assertEqual(self.upstream_seen.seen["path"], "/g/tok/v1/chat/completions")

    def test_upstream_model_name_rewritten(self):
        body = replace_model_name(b'{"model":"embedding","input":["hi"]}', "bge-m3")
        self.assertEqual(json.loads(body)["model"], "bge-m3")
        self.assertEqual(json.loads(body)["input"], ["hi"])
        self.assertEqual(replace_model_name(b"not-json", "x"), b"not-json")

    def test_rerank_not_configured_returns_503(self):
        payload = json.dumps({"model": "bge-reranker", "query": "q", "documents": ["a"]})
        status, body = self._signed_request("POST", "/api/v1/rerank", payload)
        self.assertEqual(status, 503)
        self.assertIn("not configured", json.loads(body)["error"])

    def test_doc_reader_submit_and_poll(self):
        payload = json.dumps({
            "file_name": "note.md",
            "file_type": "md",
            "file_content": base64.b64encode("# Title\n\nbody".encode()).decode(),
        })
        status, body = self._signed_request("POST", "/api/v1/doc/reader", payload)
        self.assertEqual(status, 202)
        task_id = json.loads(body)["task_id"]
        final = None
        for _ in range(100):
            status, body = self._signed_request("GET", f"/api/v1/doc/reader/{task_id}")
            self.assertEqual(status, 200)
            final = json.loads(body)
            if final["status"] in ("completed", "failed"):
                break
            time.sleep(0.05)
        self.assertEqual(final["status"], "completed")
        self.assertIn("# Title", final["result"]["markdown_content"])

    def test_admin_app_lifecycle(self):
        req = urllib.request.Request(
            self.base_url + "/admin/apps",
            data=json.dumps({"app_name": "new-app"}).encode(),
            method="POST",
            headers={"Authorization": "Bearer admin-secret-token", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            created = json.loads(resp.read())
        self.assertTrue(created["app_id"].startswith("wk_"))
        self.assertTrue(created["app_secret"].startswith("wks_"))
        # 新凭据可签名通过
        status, _ = self._signed_request("GET", "/api/v1/health", app_id=created["app_id"], secret=created["app_secret"])
        self.assertEqual(status, 200)
        # 无 admin token 被拒绝
        req = urllib.request.Request(self.base_url + "/admin/apps")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 401)
        # 删除应用后签名失效
        req = urllib.request.Request(
            self.base_url + f"/admin/apps/{created['app_id']}",
            method="DELETE",
            headers={"Authorization": "Bearer admin-secret-token"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertTrue(json.loads(resp.read())["deleted"])
        status, _ = self._signed_request("GET", "/api/v1/health", app_id=created["app_id"], secret=created["app_secret"])
        self.assertEqual(status, 401)


if __name__ == "__main__":
    unittest.main()