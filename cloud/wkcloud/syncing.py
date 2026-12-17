"""PostgreSQL → RPDSQL 集群自动同步。

设计要点（对齐 docs/rpdsql-mysql-compat-issues.md 的 RPDSQL 5.0.2 实测限制）：

* 源库是现有 PG（只读查询，标准 SQL）；目标库是 RPDSQL aggregator（MySQL 协议）。
* 写入只用 RPDSQL 已验证可用的语法：无反引号的 INSERT / DELETE（单条件 WHERE）/ 事务；
  幂等写 = 按主键 DELETE + INSERT，不用 ON DUPLICATE KEY / REPLACE INTO。
* 不依赖列 DEFAULT / NOT NULL / INSERT 内函数：每行所有列都显式给值，时间戳由 Python 生成。
* 自动建表：按 PG 的列类型机械映射成 RPDSQL DDL；RPDSQL 保留字列（user/key/order/config/
  credentials/link）建不出来，必须通过 sync.column_renames 改名，否则该表报错跳过。
* 只同步单列主键表（复合主键表在 RPDSQL 上无法做单条件定位的幂等写）。
* 增量：表有 watermark 列（默认 updated_at）时，按 (watermark, pk) 游标翻页，水位保存在
  wk_cloud_sync_state；否则每个周期做一次按主键游标的全量刷新。
* 对账：delete_missing=true 时，全量刷新后删除目标端多出来的主键行（受 max_reconcile_rows 限制）。
"""

from __future__ import annotations

import datetime as dt
import decimal
import json
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Protocol, Sequence

from .store import CloudStoreBase, RpdsqlPool, utc_now_str

log = logging.getLogger("wkcloud.sync")

IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
RPDSQL_MAX_VARCHAR = 16383
RESERVED_COLUMNS = frozenset({"user", "key", "order", "config", "credentials", "link"})


class SyncError(Exception):
    """同步单表失败（配置或兼容性问题）。"""


@dataclass
class Column:
    name: str
    data_type: str
    udt_name: str = ""
    char_len: int | None = None
    numeric_precision: int | None = None
    numeric_scale: int | None = None


def _check_ident(name: str, what: str) -> str:
    if not IDENT_RE.match(name):
        raise SyncError(f"{what} {name!r} 不符合 RPDSQL 标识符约定（仅允许 [a-z_][a-z0-9_]*）")
    return name


def rpdsql_type_for(col: Column, table: str, overrides: dict[str, str] | None = None) -> str:
    overrides = overrides or {}
    for key in (f"{table}.{col.name}", col.name):
        if key in overrides:
            return str(overrides[key])
    dtype = (col.data_type or "").lower()
    udt = (col.udt_name or "").lower()
    if dtype in ("smallint", "integer", "bigint"):
        return "BIGINT"
    if dtype == "boolean":
        return "TINYINT(1)"
    if dtype in ("character varying", "character", "varchar", "bpchar"):
        if col.char_len is None or col.char_len > RPDSQL_MAX_VARCHAR:
            return "LONGTEXT"
        return f"VARCHAR({int(col.char_len)})"
    if dtype == "text":
        return "LONGTEXT"
    if dtype == "uuid":
        return "VARCHAR(36)"
    if dtype in ("json", "jsonb"):
        return "LONGTEXT"
    if dtype.startswith("timestamp"):
        return "DATETIME(6)"
    if dtype in ("date", "time without time zone", "time with time zone", "interval"):
        return "VARCHAR(64)"
    if dtype in ("numeric", "decimal", "real", "double precision"):
        return "DOUBLE"
    if dtype == "bytea":
        return "LONGBLOB"
    if dtype == "array" or udt.startswith("_"):
        return "LONGTEXT"
    return "LONGTEXT"


def target_column_name(source_name: str, renames: dict[str, str]) -> str:
    name = renames.get(source_name, source_name).lower()
    _check_ident(name, "列名")
    if name in RESERVED_COLUMNS:
        raise SyncError(
            f"列 {source_name!r} 映射为 RPDSQL 保留字 {name!r}，无法建表/查询；请在 sync.column_renames 里改成其它名字"
        )
    return name


def build_create_table_ddl(
    table: str,
    columns: Sequence[Column],
    pk_col: str,
    renames: dict[str, str] | None = None,
    type_overrides: dict[str, str] | None = None,
) -> str:
    _check_ident(table, "表名")
    renames = renames or {}
    parts: list[str] = []
    seen: set[str] = set()
    pk_target = target_column_name(pk_col, renames)
    for col in columns:
        target = target_column_name(col.name, renames)
        if target in seen:
            raise SyncError(f"表 {table} 列名重映射后冲突：{target}")
        seen.add(target)
        parts.append(f"{target} {rpdsql_type_for(col, table, type_overrides)}")
    parts.append(f"PRIMARY KEY ({pk_target})")
    return f"CREATE TABLE {table} ({', '.join(parts)})"


def to_rpdsql_value(value: Any) -> Any:
    """把 PG 驱动返回的值转换成 RPDSQL（pymysql）可写的值。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, dt.datetime):
        if value.tzinfo is not None:
            value = value.astimezone(dt.timezone.utc).replace(tzinfo=None)
        return value.strftime("%Y-%m-%d %H:%M:%S.%f")
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, decimal.Decimal):
        if value.is_nan() or value.is_infinite():
            return None
        return float(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    if isinstance(value, (int, float, str)):
        return value
    return str(value)


def to_state_value(value: Any) -> str | None:
    """水位 / 主键游标在 wk_cloud_sync_state 里的规范字符串形式。"""
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        if value.tzinfo is not None:
            value = value.astimezone(dt.timezone.utc).replace(tzinfo=None)
        return value.strftime("%Y-%m-%d %H:%M:%S.%f")
    if isinstance(value, (dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, decimal.Decimal):
        return str(value)
    return str(value)


def _pg_placeholder(col: Column) -> str:
    """给水位/游标参数加显式类型转换，避免 psycopg 把字符串按 text 传入导致类型不匹配。"""
    dtype = (col.data_type or "").lower()
    if dtype == "uuid":
        return "%s::uuid"
    if dtype == "timestamp with time zone":
        return "%s::timestamptz"
    if dtype == "timestamp without time zone":
        return "%s::timestamp"
    if dtype == "date":
        return "%s::date"
    if dtype in ("smallint", "integer", "bigint"):
        return "%s::bigint"
    if dtype in ("numeric", "decimal", "real", "double precision"):
        return "%s::double precision"
    if dtype == "boolean":
        return "%s::boolean"
    return "%s"


def build_full_select(
    table: str,
    columns: Sequence[Column],
    pk: Column,
    last_pk: str | None,
    limit: int,
) -> tuple[str, list[Any]]:
    cols = ", ".join(_check_ident(c.name, "列名") for c in columns)
    sql = f"SELECT {cols} FROM {table}"
    params: list[Any] = []
    if last_pk is not None:
        sql += f" WHERE {pk.name} > {_pg_placeholder(pk)}"
        params.append(last_pk)
    sql += f" ORDER BY {pk.name} LIMIT %s"
    params.append(limit)
    return sql, params


def build_incremental_select(
    table: str,
    columns: Sequence[Column],
    wm: Column,
    pk: Column,
    cursor: tuple[str, str] | None,
    limit: int,
    min_watermark: str | None = None,
) -> tuple[str, list[Any]]:
    """增量查询。

    cursor=(watermark, pk) 时按 (wm, pk) 严格大于翻页；只有 min_watermark 时用 wm >= 水位
    重读边界行（幂等写入），用于全量拷贝之后接续增量。
    """
    cols = ", ".join(_check_ident(c.name, "列名") for c in columns)
    sql = f"SELECT {cols} FROM {table} WHERE {wm.name} IS NOT NULL"
    params: list[Any] = []
    if cursor is not None:
        wm_ph = _pg_placeholder(wm)
        pk_ph = _pg_placeholder(pk)
        sql += f" AND ({wm.name} > {wm_ph} OR ({wm.name} = {wm_ph} AND {pk.name} > {pk_ph}))"
        params.extend([cursor[0], cursor[0], cursor[1]])
    elif min_watermark is not None:
        sql += f" AND {wm.name} >= {_pg_placeholder(wm)}"
        params.append(min_watermark)
    sql += f" ORDER BY {wm.name}, {pk.name} LIMIT %s"
    params.append(limit)
    return sql, params


class SourceReader(Protocol):
    def columns(self, table: str) -> list[Column]: ...
    def primary_key(self, table: str) -> list[str]: ...
    def list_tables(self) -> list[str]: ...
    def fetch_rows(self, sql: str, params: Sequence[Any]) -> list[dict[str, Any]]: ...


class PostgresSource:
    """现有 WellKnown PostgreSQL（ParadeDB）只读访问。优先 psycopg3，其次 psycopg2。"""

    def __init__(self, dsn: str, connect_timeout: int = 5):
        if not dsn:
            raise SyncError("sync.source.dsn 未配置（可用环境变量 WKCLOUD_SYNC_PG_DSN 覆盖）")
        self.dsn = dsn
        self.connect_timeout = connect_timeout
        self._conn = None
        self._driver = ""

    def _connect(self):
        if self._conn is not None:
            return self._conn
        try:
            import psycopg
            from psycopg.rows import dict_row

            self._conn = psycopg.connect(
                self.dsn, connect_timeout=self.connect_timeout, row_factory=dict_row, autocommit=True
            )
            self._driver = "psycopg"
        except ImportError:
            import psycopg2
            import psycopg2.extras

            self._conn = psycopg2.connect(self.dsn, connect_timeout=self.connect_timeout)
            self._conn.autocommit = True
            self._driver = "psycopg2"
        return self._conn

    def _fetch(self, sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        conn = self._connect()
        if self._driver == "psycopg":
            with conn.cursor() as cur:
                cur.execute(sql, tuple(params))
                return [dict(r) for r in cur.fetchall()]
        import psycopg2.extras

        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, tuple(params))
            return [dict(r) for r in cur.fetchall()]

    def columns(self, table: str) -> list[Column]:
        rows = self._fetch(
            "SELECT column_name, data_type, udt_name, character_maximum_length, "
            "numeric_precision, numeric_scale FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = %s ORDER BY ordinal_position",
            (table,),
        )
        return [
            Column(
                name=r["column_name"],
                data_type=r["data_type"] or "",
                udt_name=r.get("udt_name") or "",
                char_len=r.get("character_maximum_length"),
                numeric_precision=r.get("numeric_precision"),
                numeric_scale=r.get("numeric_scale"),
            )
            for r in rows
        ]

    def primary_key(self, table: str) -> list[str]:
        rows = self._fetch(
            "SELECT a.attname AS column_name FROM pg_index i "
            "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) "
            "WHERE i.indrelid = to_regclass(%s) AND i.indisprimary "
            "ORDER BY array_position(i.indkey, a.attnum)",
            (f"public.{table}",),
        )
        return [r["column_name"] for r in rows]

    def list_tables(self) -> list[str]:
        rows = self._fetch(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename", ()
        )
        return [r["tablename"] for r in rows]

    def fetch_rows(self, sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        return self._fetch(sql, params)

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None


class SyncTarget:
    """RPDSQL aggregator 写端。"""

    def __init__(self, pool: RpdsqlPool):
        self.pool = pool

    def existing_tables(self) -> set[str]:
        rows = self.pool.query("SHOW TABLES")
        names: set[str] = set()
        for row in rows:
            values = list(row.values())
            if values:
                names.add(str(values[0]))
        return names

    def table_exists(self, table: str) -> bool:
        return table in self.existing_tables()

    def create_table(self, ddl: str) -> None:
        self.pool.execute(ddl)

    def replace_batch(
        self,
        table: str,
        source_columns: Sequence[str],
        target_columns: Sequence[str],
        pk_source: str,
        pk_target: str,
        rows: Sequence[dict[str, Any]],
    ) -> int:
        """事务内按主键 DELETE + INSERT 一整批行（幂等）。"""
        if not rows:
            return 0
        insert_sql = (
            f"INSERT INTO {table} ({', '.join(target_columns)}) "
            f"VALUES ({', '.join(['%s'] * len(target_columns))})"
        )
        delete_sql = f"DELETE FROM {table} WHERE {pk_target} = %s"
        count = 0
        with self.pool.transaction() as tx:
            for row in rows:
                tx.execute(delete_sql, (to_rpdsql_value(row[pk_source]),))
                tx.execute(insert_sql, tuple(to_rpdsql_value(row[c]) for c in source_columns))
                count += 1
        return count

    def fetch_pks(self, table: str, pk_col: str) -> set[str]:
        rows = self.pool.query(f"SELECT {pk_col} AS pk FROM {table}")
        return {str(r["pk"]) for r in rows if r.get("pk") is not None}

    def delete_by_pks(self, table: str, pk_col: str, pks: Sequence[str]) -> int:
        deleted = 0
        for pk in pks:
            deleted += self.pool.execute(f"DELETE FROM {table} WHERE {pk_col} = %s", (pk,))
        return deleted


def resolve_sync_target(cfg: dict[str, Any], store: CloudStoreBase) -> SyncTarget:
    """按 sync.target_database 选择同步写入的 RPDSQL 连接；未设置或与主库相同则复用 store 的池。"""
    from .store import RpdsqlPool, RpdsqlStore

    if not isinstance(store, RpdsqlStore):
        raise SyncError("sync requires storage.driver=rpdsql")
    sync_cfg = cfg.get("sync", {}) or {}
    target_db = str(sync_cfg.get("target_database") or "").strip()
    cluster_cfg = cfg.get("rpdsql_cluster", {}) or {}
    cluster_db = str(cluster_cfg.get("database") or "")
    if target_db and target_db != cluster_db:
        cluster = dict(cluster_cfg)
        cluster["database"] = target_db
        return SyncTarget(RpdsqlPool(cluster))
    return SyncTarget(store.pool)


@dataclass
class SyncTableResult:
    table: str
    ok: bool
    mode: str
    rows: int = 0
    error: str = ""


class SyncEngine:
    def __init__(
        self,
        cfg: dict[str, Any],
        source: SourceReader,
        target: SyncTarget,
        state_store: CloudStoreBase,
        clock: Callable[[], float] = time.time,
    ):
        sync_cfg = cfg.get("sync", {}) or {}
        self.cfg = cfg
        self.source = source
        self.target = target
        self.state_store = state_store
        self.clock = clock
        self.tables: list[str] = list(sync_cfg.get("tables") or [])
        self.batch_size = max(1, int(sync_cfg.get("batch_size", 500)))
        self.watermark_column = str(sync_cfg.get("watermark_column") or "updated_at")
        self.full_sync_interval = int(sync_cfg.get("full_sync_interval_seconds", 86400))
        self.delete_missing = bool(sync_cfg.get("delete_missing", False))
        self.auto_create = bool(sync_cfg.get("auto_create_tables", True))
        self.column_renames: dict[str, dict[str, str]] = sync_cfg.get("column_renames") or {}
        self.type_overrides: dict[str, str] = sync_cfg.get("type_overrides") or {}
        self.max_reconcile_rows = int(sync_cfg.get("max_reconcile_rows", 200000))
        self._last_full_at: dict[str, float] = {}

    # ---- 表清单 ----
    def resolve_tables(self) -> list[str]:
        if self.tables and self.tables != ["*"]:
            return list(self.tables)
        try:
            discovered = self.source.list_tables()
        except Exception as exc:  # noqa: BLE001
            raise SyncError(f"无法枚举源库表清单：{exc}") from exc
        return [t for t in discovered if not t.startswith("_")]

    # ---- 主流程 ----
    def run_cycle(self, force_full: bool = False) -> list[SyncTableResult]:
        results: list[SyncTableResult] = []
        for table in self.resolve_tables():
            try:
                results.append(self.sync_table(table, force_full=force_full))
            except Exception as exc:  # noqa: BLE001 - 单表失败不拖垮其它表
                log.exception("sync table %s failed", table)
                self._save_state(table, None, None, 0, "error", str(exc))
                results.append(SyncTableResult(table=table, ok=False, mode="error", error=str(exc)))
        return results

    def sync_table(self, table: str, force_full: bool = False) -> SyncTableResult:
        _check_ident(table, "表名")
        columns = self.source.columns(table)
        if not columns:
            raise SyncError(f"源库未找到表 public.{table}")
        col_by_name = {c.name: c for c in columns}
        pk_cols = self.source.primary_key(table)
        if len(pk_cols) != 1:
            raise SyncError(
                f"表 {table} 的主键为 {pk_cols or '空'}；RPDSQL 自动同步只支持单列主键表"
                "（多条件 DELETE 不受支持）"
            )
        pk_name = pk_cols[0]
        pk = col_by_name[pk_name]
        renames = self.column_renames.get(table, {}) or {}
        target_columns = [target_column_name(c.name, renames) for c in columns]
        pk_target = target_column_name(pk_name, renames)
        wm = col_by_name.get(self.watermark_column)

        if not self.target.table_exists(table):
            if not self.auto_create:
                raise SyncError(f"目标库缺少表 {table}，且 sync.auto_create_tables=false")
            ddl = build_create_table_ddl(table, columns, pk_name, renames, self.type_overrides)
            log.info("create target table: %s", ddl)
            self.target.create_table(ddl)

        state = self.state_store.get_sync_state(table) or {}
        now = self.clock()
        last_full = self._last_full_at.get(table)
        due_full = (
            force_full
            or wm is None
            or not state.get("watermark")
            or last_full is None
            or (now - last_full) >= self.full_sync_interval
        )

        source_column_names = [c.name for c in columns]
        if due_full:
            total, watermark_value, _ = self._full_copy(
                table, columns, source_column_names, target_columns, pk_name, pk_target, pk=pk, wm=wm
            )
            if self.delete_missing:
                self._reconcile_missing_pks(table, pk_target)
            self._last_full_at[table] = now
            # 全量按主键顺序拷贝，最后一行不一定是最大水位；游标留空，下一轮增量从
            # watermark >= 边界重读（写入幂等）。
            self._save_state(table, watermark_value, None, total, "ok", "")
            return SyncTableResult(table=table, ok=True, mode="full", rows=total)

        cursor: tuple[str, str] | None = None
        min_watermark: str | None = None
        if state.get("watermark") and state.get("last_pk"):
            cursor = (str(state["watermark"]), str(state["last_pk"]))
        elif state.get("watermark"):
            min_watermark = str(state["watermark"])
        total = 0
        max_batches = 100000
        for _ in range(max_batches):
            assert wm is not None
            sql, params = build_incremental_select(
                table, columns, wm, pk, cursor, self.batch_size, min_watermark=min_watermark
            )
            rows = self.source.fetch_rows(sql, params)
            if not rows:
                break
            total += self.target.replace_batch(
                table, source_column_names, target_columns, pk_name, pk_target, rows
            )
            last = rows[-1]
            cursor = (to_state_value(last[wm.name]) or "", to_state_value(last[pk_name]) or "")
            min_watermark = None
            if len(rows) < self.batch_size:
                break
        new_wm = cursor[0] if cursor else state.get("watermark")
        new_pk = cursor[1] if cursor else state.get("last_pk")
        self._save_state(table, new_wm, new_pk, total, "ok", "")
        return SyncTableResult(table=table, ok=True, mode="incremental", rows=total)

    # ---- 内部辅助 ----
    def _full_copy(
        self,
        table: str,
        columns: Sequence[Column],
        source_columns: Sequence[str],
        target_columns: Sequence[str],
        pk_name: str,
        pk_target: str,
        pk: Column,
        wm: Column | None,
    ) -> tuple[int, str | None, str | None]:
        """按主键游标分页全量复制；返回 (总行数, 最大水位, 最后一页最大水位行主键)。"""
        last_pk: str | None = None
        total = 0
        max_wm: str | None = None
        while True:
            sql, params = build_full_select(table, columns, pk, last_pk, self.batch_size)
            rows = self.source.fetch_rows(sql, params)
            if not rows:
                break
            total += self.target.replace_batch(
                table, source_columns, target_columns, pk_name, pk_target, rows
            )
            last_pk = to_state_value(rows[-1][pk_name])
            if wm is not None:
                wm_values = [
                    to_state_value(r.get(wm.name)) for r in rows if r.get(wm.name) is not None
                ]
                if wm_values and (max_wm is None or max(wm_values) > max_wm):
                    max_wm = max(wm_values)
            if len(rows) < self.batch_size:
                break
        return total, max_wm, last_pk

    def _reconcile_missing_pks(self, table: str, pk_target: str) -> None:
        source_pks = self._fetch_source_all_pks(table)
        if source_pks is None:
            return
        target_pks = self.target.fetch_pks(table, pk_target)
        missing = sorted(target_pks - source_pks)
        if missing:
            log.info("reconcile %s: delete %d rows missing from source", table, len(missing))
            self.target.delete_by_pks(table, pk_target, missing)

    def _fetch_source_all_pks(self, table: str) -> set[str] | None:
        pks: set[str] = set()
        count = 0
        for row in self._iter_source_pk_rows(table):
            pks.add(str(row))
            count += 1
            if count > self.max_reconcile_rows:
                log.warning(
                    "reconcile skipped for %s: rows exceed max_reconcile_rows=%d",
                    table,
                    self.max_reconcile_rows,
                )
                return None
        return pks

    def _iter_source_pk_rows(self, table: str) -> Iterator[Any]:
        pk_cols = self.source.primary_key(table)
        if len(pk_cols) != 1:
            return
        pk = pk_cols[0]
        last_pk: str | None = None
        col = next((c for c in self.source.columns(table) if c.name == pk), Column(pk, "text"))
        while True:
            sql = f"SELECT {pk} FROM {table}"
            params: list[Any] = []
            if last_pk is not None:
                sql += f" WHERE {pk} > {_pg_placeholder(col)}"
                params.append(last_pk)
            sql += f" ORDER BY {pk} LIMIT %s"
            params.append(self.batch_size)
            rows = self.source.fetch_rows(sql, params)
            if not rows:
                break
            for r in rows:
                yield r[pk]
            last_pk = to_state_value(rows[-1][pk])
            if len(rows) < self.batch_size:
                break

    def _save_state(
        self,
        table: str,
        watermark: str | None,
        last_pk: str | None,
        synced_rows: int,
        status: str,
        error: str,
    ) -> None:
        self.state_store.save_sync_state(
            {
                "table_name": table,
                "watermark": watermark,
                "last_pk": last_pk,
                "synced_rows": int(synced_rows),
                "status": status,
                "last_error": error[:4000] if error else "",
                "updated_at": utc_now_str(),
            }
        )


def run_forever(
    engine: SyncEngine,
    interval_seconds: float,
    stop_event: threading.Event,
    on_cycle: Callable[[list[SyncTableResult]], None] | None = None,
) -> None:
    """后台同步循环：立即跑一轮，之后每 interval_seconds 跑一轮。"""
    interval = max(1.0, float(interval_seconds))
    while not stop_event.is_set():
        started = time.time()
        try:
            results = engine.run_cycle()
            if on_cycle:
                on_cycle(results)
        except Exception:  # noqa: BLE001
            log.exception("sync cycle failed")
        elapsed = time.time() - started
        stop_event.wait(max(0.1, interval - elapsed))