"""WellKnown Cloud 存储层。

* RpdsqlPool  ：RPDSQL 集群连接池（MySQL 协议，text protocol，不依赖预处理语句和 COM_PING）
* RpdsqlStore ：云服务元数据存储（应用凭证、解析任务、调用记录、同步状态）
* MemoryStore ：本地开发与单元测试用的内存实现

RPDSQL 5.0.2 的已知限制在 SQL 写法里已规避：
  * 不使用反引号 / 保留字列名（user、key、order、config、credentials、link）；
  * 不使用 ON DUPLICATE KEY / REPLACE INTO —— 幂等写统一「按主键 DELETE + INSERT」；
  * 不使用多条件 WHERE 的 UPDATE / DELETE —— 所有写操作只按单列主键定位；
  * 不使用 DEFAULT / NOT NULL 兜底 / INSERT 内函数（NOW() 等），时间戳由应用侧生成；
  * 健康检查用 SELECT 1，不调用 COM_PING。
"""

from __future__ import annotations

import contextlib
import datetime as dt
import decimal
import json
import math
import queue
import threading
import uuid
from pathlib import Path
from typing import Any, Iterator, Sequence

SCHEMA_FILE = Path(__file__).resolve().parent.parent / "schema" / "000001_init.up.sql"

APP_COLUMNS = ("app_id", "app_secret", "app_name", "status", "created_at", "updated_at")
TASK_COLUMNS = (
    "task_id",
    "app_id",
    "status",
    "file_name",
    "file_type",
    "progress",
    "result_json",
    "error_message",
    "created_at",
    "updated_at",
)
USAGE_COLUMNS = (
    "usage_id",
    "app_id",
    "capability",
    "model_name",
    "status_code",
    "latency_ms",
    "error_message",
    "created_at",
)
SYNC_STATE_COLUMNS = (
    "table_name",
    "watermark",
    "last_pk",
    "synced_rows",
    "status",
    "last_error",
    "updated_at",
)

# 表名 -> (主键列, 全量列)。仅云服务内部表，名称固定。
TABLES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "wk_cloud_apps": (("app_id",), APP_COLUMNS),
    "wk_cloud_doc_tasks": (("task_id",), TASK_COLUMNS),
    "wk_cloud_usage": (("usage_id",), USAGE_COLUMNS),
    "wk_cloud_sync_state": (("table_name",), SYNC_STATE_COLUMNS),
}


def utc_now_str() -> str:
    """UTC 时间字符串（DATETIME(6) 可接受的字面量）。"""
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def load_schema_statements() -> list[tuple[str, str]]:
    """解析 schema 文件，返回 [(table_name, sql), ...]。"""
    statements: list[tuple[str, str]] = []
    for raw_line in SCHEMA_FILE.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("--") or not line.endswith(";"):
            continue
        sql = line[:-1].strip()
        upper = sql.upper()
        if not upper.startswith("CREATE TABLE "):
            continue
        table = sql[len("CREATE TABLE ") :].split("(", 1)[0].strip()
        statements.append((table, sql))
    return statements


def _insert_sql(table: str, columns: tuple[str, ...]) -> str:
    cols = ", ".join(columns)
    marks = ", ".join(["%s"] * len(columns))
    return f"INSERT INTO {table} ({cols}) VALUES ({marks})"


def _update_sql(table: str, pk_col: str, columns: tuple[str, ...]) -> str:
    sets = ", ".join(f"{c} = %s" for c in columns if c != pk_col)
    return f"UPDATE {table} SET {sets} WHERE {pk_col} = %s"


def sql_literal(value: Any) -> str:
    """把 Python 值渲染成 RPDSQL 5.0.2 可接受的 SQL 字面量。

    实测 RPDSQL 不认 MySQL 的反斜杠转义（'lwf\\'s' 会报语法错误），但支持标准 SQL 的
    单引号双写（'lwf''s'），且反斜杠按普通字符处理。所以参数一律由本函数内联，
    不走 pymysql 自带的 escape_string。
    """
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return "NULL"
        return repr(value)
    if isinstance(value, decimal.Decimal):
        if value.is_nan() or value.is_infinite():
            return "NULL"
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "X'" + bytes(value).hex() + "'"
    if isinstance(value, dt.datetime):
        return "'" + value.isoformat(sep=" ") + "'"
    if isinstance(value, (dt.date, dt.time)):
        return "'" + value.isoformat() + "'"
    return "'" + str(value).replace("'", "''") + "'"


def render_sql(sql: str, params: Sequence[Any]) -> str:
    """把 SQL 里的 %s 占位符替换成 sql_literal（%% 表示字面 %）。"""
    params = list(params)
    out: list[str] = []
    i = 0
    idx = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "%" and i + 1 < n:
            nxt = sql[i + 1]
            if nxt == "s":
                if idx >= len(params):
                    raise ValueError(f"SQL 占位符多于参数：{sql}")
                out.append(sql_literal(params[idx]))
                idx += 1
                i += 2
                continue
            if nxt == "%":
                out.append("%")
                i += 2
                continue
        out.append(ch)
        i += 1
    if idx != len(params):
        raise ValueError(f"SQL 参数多于占位符：{sql}")
    return "".join(out)


_CURSOR_CLASS: Any = None


def _rpdsql_cursor_class():
    """pymysql DictCursor 子类：绕过 pymysql 的 MySQL 反斜杠转义，改用标准 SQL 字面量。"""
    global _CURSOR_CLASS
    if _CURSOR_CLASS is None:
        import pymysql.cursors

        class RpdsqlDictCursor(pymysql.cursors.DictCursor):
            def _mogrify(self, query: str, args: Any) -> str:
                if args is None:
                    return query
                if isinstance(args, dict):
                    return super()._mogrify(query, args)
                if isinstance(args, (list, tuple)):
                    return render_sql(query, args)
                return render_sql(query, (args,))

            # pymysql 1.1 的 execute() 调 _mogrify；旧版本和外部调用走 mogrify，一并覆盖。
            mogrify = _mogrify

        _CURSOR_CLASS = RpdsqlDictCursor
    return _CURSOR_CLASS


class RpdsqlPool:
    """RPDSQL aggregator 连接池（pymysql，text protocol）。"""

    def __init__(self, cluster_cfg: dict[str, Any]):
        self.cfg = cluster_cfg
        self._pool: queue.LifoQueue = queue.LifoQueue(maxsize=max(1, int(cluster_cfg.get("pool_size", 4))))
        self._closed = False

    @property
    def aggregator(self) -> tuple[str, int]:
        agg = self.cfg.get("aggregator") or {}
        return str(agg.get("host", "")), int(agg.get("port", 13316))

    def _new_connection(self):
        try:
            import pymysql  # 延迟导入：MemoryStore / 单元测试不依赖 pymysql
            import pymysql.cursors
        except ImportError as exc:  # pragma: no cover - 运行环境缺依赖时给出明确提示
            raise RuntimeError("pymysql is required for RPDSQL storage (pip install pymysql)") from exc
        host, port = self.aggregator
        return pymysql.connect(
            host=host,
            port=port,
            user=str(self.cfg.get("user", "")),
            password=str(self.cfg.get("password", "")),
            database=str(self.cfg.get("database") or "") or None,
            charset=str(self.cfg.get("charset", "utf8mb4")),
            connect_timeout=int(self.cfg.get("connect_timeout_seconds", 5)),
            read_timeout=int(self.cfg.get("read_timeout_seconds", 60)),
            write_timeout=int(self.cfg.get("write_timeout_seconds", 60)),
            autocommit=True,
            cursorclass=_rpdsql_cursor_class(),
        )

    def _acquire(self):
        try:
            return self._pool.get_nowait()
        except queue.Empty:
            return self._new_connection()

    def _release(self, conn) -> None:
        if self._closed or conn is None:
            return
        try:
            self._pool.put_nowait(conn)
        except queue.Full:
            with contextlib.suppress(Exception):
                conn.close()

    def _drop(self, conn) -> None:
        with contextlib.suppress(Exception):
            conn.close()

    def _run(self, fn, retries: int = 1):
        last_exc: Exception | None = None
        for _ in range(retries + 1):
            conn = self._acquire()
            try:
                return fn(conn)
            except Exception as exc:  # noqa: BLE001 - 连接类错误重试一次
                self._drop(conn)
                conn = None
                last_exc = exc
                if not _is_connection_error(exc):
                    raise
            finally:
                if conn is not None:
                    self._release(conn)
        raise last_exc  # type: ignore[misc]

    def query(self, sql: str, params: tuple[Any, ...] | list[Any] | None = None) -> list[dict[str, Any]]:
        def op(conn):
            with conn.cursor() as cur:
                cur.execute(sql, params or ())
                return list(cur.fetchall())

        return self._run(op)

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] | None = None) -> int:
        def op(conn):
            with conn.cursor() as cur:
                return cur.execute(sql, params or ())

        return self._run(op)

    @contextlib.contextmanager
    def transaction(self) -> Iterator["_Tx"]:
        conn = self._acquire()
        broken = False
        try:
            # autocommit 连接上必须显式 BEGIN，否则 DELETE/INSERT 会逐条自动提交，回滚无效。
            conn.begin()
            yield _Tx(conn)
            conn.commit()
        except Exception as exc:
            with contextlib.suppress(Exception):
                conn.rollback()
            broken = _is_connection_error(exc)
            raise
        finally:
            if broken:
                self._drop(conn)
            else:
                self._release(conn)

    def ping(self) -> bool:
        try:
            rows = self.query("SELECT 1 AS ok")
            return bool(rows)
        except Exception:  # noqa: BLE001
            return False

    def close(self) -> None:
        self._closed = True
        while True:
            try:
                conn = self._pool.get_nowait()
            except queue.Empty:
                break
            self._drop(conn)


class _Tx:
    """事务内的执行器：同一连接内执行，提交/回滚由 RpdsqlPool.transaction 控制。"""

    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql: str, params: tuple[Any, ...] | list[Any] | None = None) -> int:
        with self.conn.cursor() as cur:
            return cur.execute(sql, params or ())

    def query(self, sql: str, params: tuple[Any, ...] | list[Any] | None = None) -> list[dict[str, Any]]:
        with self.conn.cursor() as cur:
            cur.execute(sql, params or ())
            return list(cur.fetchall())


def _is_connection_error(exc: Exception) -> bool:
    name = type(exc).__name__
    if name in ("OperationalError", "InterfaceError"):
        return True
    return any(k in str(exc).lower() for k in ("gone away", "lost connection", "broken pipe", "connection"))


class CloudStoreBase:
    """云服务存储接口。"""

    driver = "base"

    # 应用凭证 -----------------------------------------------------------------
    def upsert_app(self, app: dict[str, Any]) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def get_app(self, app_id: str) -> dict[str, Any] | None:  # pragma: no cover
        raise NotImplementedError

    def list_apps(self) -> list[dict[str, Any]]:  # pragma: no cover
        raise NotImplementedError

    def delete_app(self, app_id: str) -> None:  # pragma: no cover
        raise NotImplementedError

    # 文档解析任务 -------------------------------------------------------------
    def create_task(self, task: dict[str, Any]) -> None:  # pragma: no cover
        raise NotImplementedError

    def update_task(self, task: dict[str, Any]) -> None:  # pragma: no cover
        raise NotImplementedError

    def get_task(self, task_id: str) -> dict[str, Any] | None:  # pragma: no cover
        raise NotImplementedError

    def list_tasks_by_status(self, status: str) -> list[dict[str, Any]]:  # pragma: no cover
        raise NotImplementedError

    # 调用记录 -----------------------------------------------------------------
    def record_usage(self, row: dict[str, Any]) -> None:  # pragma: no cover
        raise NotImplementedError

    # 同步状态 -----------------------------------------------------------------
    def get_sync_state(self, table_name: str) -> dict[str, Any] | None:  # pragma: no cover
        raise NotImplementedError

    def save_sync_state(self, state: dict[str, Any]) -> None:  # pragma: no cover
        raise NotImplementedError

    def list_sync_states(self) -> list[dict[str, Any]]:  # pragma: no cover
        raise NotImplementedError

    # 生命周期 -----------------------------------------------------------------
    def ensure_schema(self) -> list[str]:  # pragma: no cover
        raise NotImplementedError

    def ping(self) -> bool:  # pragma: no cover
        raise NotImplementedError

    def close(self) -> None:
        pass


class RpdsqlStore(CloudStoreBase):
    driver = "rpdsql"

    def __init__(self, pool: RpdsqlPool):
        self.pool = pool

    def ensure_schema(self) -> list[str]:
        existing = self._existing_tables()
        created: list[str] = []
        for table, sql in load_schema_statements():
            if table in existing:
                continue
            self.pool.execute(sql)
            created.append(table)
        return created

    def _existing_tables(self) -> set[str]:
        rows = self.pool.query("SHOW TABLES")
        names: set[str] = set()
        for row in rows:
            values = list(row.values())
            if values:
                names.add(str(values[0]))
        return names

    # --- 通用幂等写：按单列主键 DELETE + INSERT ---
    def _replace(self, table: str, row: dict[str, Any]) -> None:
        pk_cols, columns = TABLES[table]
        pk_col = pk_cols[0]
        with self.pool.transaction() as tx:
            tx.execute(f"DELETE FROM {table} WHERE {pk_col} = %s", (row[pk_col],))
            tx.execute(_insert_sql(table, columns), tuple(row.get(c) for c in columns))

    def upsert_app(self, app: dict[str, Any]) -> None:
        self._replace("wk_cloud_apps", app)

    def get_app(self, app_id: str) -> dict[str, Any] | None:
        rows = self.pool.query(
            "SELECT app_id, app_secret, app_name, status, created_at, updated_at FROM wk_cloud_apps WHERE app_id = %s",
            (app_id,),
        )
        return rows[0] if rows else None

    def list_apps(self) -> list[dict[str, Any]]:
        return self.pool.query(
            "SELECT app_id, app_secret, app_name, status, created_at, updated_at FROM wk_cloud_apps"
        )

    def delete_app(self, app_id: str) -> None:
        self.pool.execute("DELETE FROM wk_cloud_apps WHERE app_id = %s", (app_id,))

    def create_task(self, task: dict[str, Any]) -> None:
        self.pool.execute(_insert_sql("wk_cloud_doc_tasks", TASK_COLUMNS), tuple(task.get(c) for c in TASK_COLUMNS))

    def update_task(self, task: dict[str, Any]) -> None:
        cols = [c for c in TASK_COLUMNS if c != "task_id"]
        self.pool.execute(_update_sql("wk_cloud_doc_tasks", "task_id", TASK_COLUMNS), tuple(task.get(c) for c in cols) + (task["task_id"],))

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        rows = self.pool.query(
            f"SELECT {', '.join(TASK_COLUMNS)} FROM wk_cloud_doc_tasks WHERE task_id = %s", (task_id,)
        )
        return rows[0] if rows else None

    def list_tasks_by_status(self, status: str) -> list[dict[str, Any]]:
        return self.pool.query(
            f"SELECT {', '.join(TASK_COLUMNS)} FROM wk_cloud_doc_tasks WHERE status = %s", (status,)
        )

    def record_usage(self, row: dict[str, Any]) -> None:
        self.pool.execute(_insert_sql("wk_cloud_usage", USAGE_COLUMNS), tuple(row.get(c) for c in USAGE_COLUMNS))

    def get_sync_state(self, table_name: str) -> dict[str, Any] | None:
        rows = self.pool.query(
            f"SELECT {', '.join(SYNC_STATE_COLUMNS)} FROM wk_cloud_sync_state WHERE table_name = %s", (table_name,)
        )
        return rows[0] if rows else None

    def save_sync_state(self, state: dict[str, Any]) -> None:
        self._replace("wk_cloud_sync_state", state)

    def list_sync_states(self) -> list[dict[str, Any]]:
        return self.pool.query(f"SELECT {', '.join(SYNC_STATE_COLUMNS)} FROM wk_cloud_sync_state")

    def ping(self) -> bool:
        return self.pool.ping()

    def close(self) -> None:
        self.pool.close()


class MemoryStore(CloudStoreBase):
    """内存实现：本地开发、单元测试，以及 RPDSQL 不可用时的降级演示。"""

    driver = "memory"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._apps: dict[str, dict[str, Any]] = {}
        self._tasks: dict[str, dict[str, Any]] = {}
        self._usage: list[dict[str, Any]] = []
        self._sync_states: dict[str, dict[str, Any]] = {}
        self._tables: set[str] = set()

    def ensure_schema(self) -> list[str]:
        with self._lock:
            created = [t for t, _ in load_schema_statements() if t not in self._tables]
            for table, _ in load_schema_statements():
                self._tables.add(table)
            return created

    def upsert_app(self, app: dict[str, Any]) -> None:
        with self._lock:
            self._apps[app["app_id"]] = dict(app)

    def get_app(self, app_id: str) -> dict[str, Any] | None:
        with self._lock:
            app = self._apps.get(app_id)
            return dict(app) if app else None

    def list_apps(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(a) for a in self._apps.values()]

    def delete_app(self, app_id: str) -> None:
        with self._lock:
            self._apps.pop(app_id, None)

    def create_task(self, task: dict[str, Any]) -> None:
        with self._lock:
            self._tasks[task["task_id"]] = dict(task)

    def update_task(self, task: dict[str, Any]) -> None:
        with self._lock:
            self._tasks[task["task_id"]] = dict(task)

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            task = self._tasks.get(task_id)
            return dict(task) if task else None

    def list_tasks_by_status(self, status: str) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(t) for t in self._tasks.values() if t.get("status") == status]

    def record_usage(self, row: dict[str, Any]) -> None:
        with self._lock:
            self._usage.append(dict(row))

    def usage_rows(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._usage]

    def get_sync_state(self, table_name: str) -> dict[str, Any] | None:
        with self._lock:
            state = self._sync_states.get(table_name)
            return dict(state) if state else None

    def save_sync_state(self, state: dict[str, Any]) -> None:
        with self._lock:
            self._sync_states[state["table_name"]] = dict(state)

    def list_sync_states(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(s) for s in self._sync_states.values()]

    def ping(self) -> bool:
        return True


def build_store(cfg: dict[str, Any]) -> CloudStoreBase:
    driver = str(cfg.get("storage", {}).get("driver", "rpdsql")).lower()
    if driver == "memory":
        store: CloudStoreBase = MemoryStore()
    elif driver == "rpdsql":
        store = RpdsqlStore(RpdsqlPool(cfg["rpdsql_cluster"]))
    else:
        raise ValueError(f"unsupported storage driver: {driver}")
    if cfg.get("storage", {}).get("auto_migrate", True):
        store.ensure_schema()
    return store


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"