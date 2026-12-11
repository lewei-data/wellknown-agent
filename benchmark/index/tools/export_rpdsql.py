"""把本地 SQLite 的结果推送到 RPDSQL（MySQL 协议）。

用法:
  python tools/export_rpdsql.py                 # 指数 + 广度 + 站点（轻量，推荐）
  python tools/export_rpdsql.py --with-detail   # 追加站点得分与变更事件（较大）
  python tools/export_rpdsql.py --host 192.168.31.207 --port 13316 -u wkbot -p 12345678

RPDSQL 的 wkbot 账号没有 DELETE 权限，所以采用 TRUNCATE + 全量重灌；
本地 SQLite 是真源，重灌永远可重放。
"""
from __future__ import annotations

import argparse
import pathlib
import sqlite3
import sys

import pymysql

BASE = pathlib.Path(__file__).resolve().parent.parent
DDL = BASE / "sql" / "schema_rpdsql.sql"
DB = BASE / "var" / "wkindex.db"


def sqlite_rows(sql: str, args=()):
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    rows = [tuple(r) for r in con.execute(sql, args)]
    con.close()
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="192.168.31.207")
    ap.add_argument("--port", type=int, default=13316)
    ap.add_argument("-u", "--user", default="root")
    ap.add_argument("-p", "--password", default="")
    ap.add_argument("--database", default="wkbot")
    ap.add_argument("--with-detail", action="store_true", help="同时导出站点得分与变更事件")
    args = ap.parse_args()

    ddl = DDL.read_text(encoding="utf-8")
    ddl = "\n".join(l for l in ddl.splitlines() if not l.strip().startswith("--"))
    stmts = [s.strip() for s in ddl.split(";") if s.strip()]
    con = pymysql.connect(host=args.host, port=args.port, user=args.user,
                          password=args.password, database=args.database,
                          charset="utf8mb4", autocommit=True)
    cur = con.cursor()
    for s in stmts:
        try:
            cur.execute(s)
        except Exception as e:  # noqa: BLE001
            print("DDL warn:", str(e)[:120])

    jobs = [
        ("idx_index_daily",
         "SELECT code, obs_date, cohort, scope, value, mean, n, ci_low, ci_high FROM index_daily",
         ["code", "obs_date", "cohort", "scope", "value", "mean", "n", "ci_low", "ci_high"]),
        ("idx_breadth",
         "SELECT obs_date, cohort, scope, metric, value, n FROM breadth",
         ["obs_date", "cohort", "scope", "metric", "value", "n"]),
        ("idx_site",
         "SELECT site_id, host, root, cohort, sources, stratum, industry, brand, first_seen, active FROM site",
         ["site_id", "host", "root", "cohort", "sources", "stratum", "industry", "brand", "first_seen", "active"]),
    ]
    if args.with_detail:
        jobs += [
            ("idx_score_daily",
             "SELECT site_id, obs_date, l1, l2, l3, l1_json, l2_json, l3_json, rule_version FROM score",
             ["site_id", "obs_date", "l1", "l2", "l3", "l1_json", "l2_json", "l3_json", "rule_version"]),
            ("idx_change_event",
             "SELECT site_id, path, obs_date, kind, old_sha, new_sha, bytes_delta, summary FROM change_event",
             ["site_id", "path", "obs_date", "kind", "old_sha", "new_sha", "bytes_delta", "summary"]),
        ]

    for table, sql, cols in jobs:
        rows = sqlite_rows(sql)
        cur.execute(f"TRUNCATE TABLE {table}")
        if rows:
            ph = ",".join(["%s"] * len(cols))
            for i in range(0, len(rows), 500):
                cur.executemany(f"INSERT INTO {table} ({','.join(cols)}) VALUES ({ph})",
                               rows[i:i + 500])
        print(f"{table}: {len(rows)} rows")

    cur.close()
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
