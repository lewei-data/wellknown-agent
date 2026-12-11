#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 wellknown-agent 的两批扫描结果导入 Rapids RPDSQL(MySQL 协议兼容)。

表:
  geo_benchmark_domain  3000 条 GEO/AEO/A2A 扫描基准
  geo_cn_brand          211 条国内品牌厂商检测

示例:
  python load_rpdsql.py --host 192.168.31.10 --port 3306 -u root -p xxx --database geo_scan
  python load_rpdsql.py --dry-run            # 只解析校验, 不连库
  python load_rpdsql.py ... --check-only     # 只建表并打印版本, 不导数据
  python load_rpdsql.py ... --replace        # 先清空两表再导入
"""
import argparse
import csv
import io
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)  # benchmark/
BENCHMARK_CSV = os.path.join(ROOT, "data", "geo_aeo_a2a_3000.csv")
CN_CSV = os.path.join(ROOT, "data", "cn_brands_probe.csv")


def parse_dt(value):
    """'2026-12-11T05:44:57+0800' / '2026-12-11T05:53:32' -> datetime"""
    v = (value or "").strip()
    if not v:
        return None
    v = v.replace("T", " ")
    if v.endswith("Z"):
        v = v[:-1]
    if len(v) > 19 and v[19] in "+-":
        v = v[:19]
    if len(v) > 19 and v[19] == ".":
        v = v[:19]
    try:
        return datetime.strptime(v[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def parse_date(value):
    v = (value or "").strip().replace("T", " ")
    if len(v) >= 10 and v[4] == "-" and v[7] == "-":
        try:
            return datetime.strptime(v[:10], "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


def to_int(value):
    v = (value or "").strip()
    if v == "":
        return None
    try:
        return int(float(v))
    except ValueError:
        return None


def to_str(value, limit):
    v = (value or "").strip()
    return v[:limit] if v else None


def load_benchmark(path):
    rows = []
    with io.open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            rows.append((
                int(r["id"]),
                to_str(r["host"], 255),
                to_str(r["url"], 512),
                to_str(r["sources"], 64),
                to_int(r["expected_llms_txt"]) or 0,
                to_int(r["expected_agent_card"]) or 0,
                to_str(r["probe_kind"], 16),
                to_int(r["probe_status"]),
                to_int(r["probe_ms"]),
                parse_date(r["captured"]),
                parse_dt(r["verified_at"]),
            ))
    return rows


def load_cn(path):
    rows = []
    with io.open(path, encoding="utf-8-sig", newline="") as f:
        for i, r in enumerate(csv.DictReader(f), 1):
            rows.append((
                i,
                to_str(r["brand"], 64),
                to_str(r["brand_en"], 64),
                to_str(r["industry"], 32),
                to_str(r["host"], 255),
                to_int(r["dns_ok"]),
                to_str(r["home_status"], 32),
                to_str(r["title"], 512),
                to_int(r["title_match"]),
                to_str(r["llms_status"], 32),
                to_int(r["llms_ok"]),
                to_str(r["llms_kind"], 32),
                to_str(r["card_status"], 32),
                to_int(r["card_ok"]),
                parse_dt(r["checked"]),
            ))
    return rows


SQL_BENCHMARK = """INSERT INTO geo_benchmark_domain
(id,host,url,sources,expected_llms_txt,expected_agent_card,probe_kind,probe_status,probe_ms,captured,verified_at)
VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"""

SQL_CN = """INSERT INTO geo_cn_brand
(id,brand,brand_en,industry,host,dns_ok,home_status,title,title_match,llms_status,llms_ok,llms_kind,card_status,card_ok,checked_at)
VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)"""


def read_schema():
    with io.open(os.path.join(HERE, "schema.sql"), encoding="utf-8") as f:
        sql = f.read()
    stmts = []
    buf = []
    for line in sql.splitlines():
        s = line.strip()
        if not s or s.startswith("--"):
            continue
        buf.append(line)
        if s.endswith(";"):
            stmts.append("\n".join(buf).rstrip(";").strip())
            buf = []
    return [s for s in stmts if s]


def main():
    ap = argparse.ArgumentParser(description="导入两批扫描结果到 RPDSQL")
    ap.add_argument("--host", default=os.getenv("RPD_HOST"))
    ap.add_argument("--port", type=int, default=int(os.getenv("RPD_PORT") or 3306))
    ap.add_argument("-u", "--user", default=os.getenv("RPD_USER"))
    ap.add_argument("-p", "--password", default=os.getenv("RPD_PASSWORD"))
    ap.add_argument("--database", "--db", dest="database", default=os.getenv("RPD_DB"))
    ap.add_argument("--benchmark-csv", default=BENCHMARK_CSV)
    ap.add_argument("--cn-csv", default=CN_CSV)
    ap.add_argument("--replace", action="store_true", help="导入前 TRUNCATE 两表")
    ap.add_argument("--only", choices=["all", "benchmark", "cn"], default="all", help="只导其中一张表")
    ap.add_argument("--dry-run", action="store_true", help="只解析, 不连库")
    ap.add_argument("--check-only", action="store_true", help="只建表并打印版本, 不导数据")
    ap.add_argument("--batch-size", type=int, default=500)
    args = ap.parse_args()

    bench = load_benchmark(args.benchmark_csv)
    cn = load_cn(args.cn_csv)
    print("[parse] benchmark=%d cn_brand=%d" % (len(bench), len(cn)))

    if args.dry_run:
        print("[dry-run] benchmark head:", bench[0][:4], "| cn head:", cn[0][:5])
        print("[dry-run] benchmark probe_kind 分布:",
              {k: sum(1 for r in bench if r[6] == k) for k in ("markdown", "json", "text", None)})
        print("[dry-run] cn llms_ok=1 数量:", sum(1 for r in cn if r[10] == 1))
        print("[dry-run] cn dns_ok=0 数量:", sum(1 for r in cn if r[5] == 0))
        return 0

    missing = [n for n, v in (("--host", args.host), ("--user", args.user),
                              ("--database", args.database)) if not v]
    if missing:
        print("[error] 缺少连接参数: " + ", ".join(missing), file=sys.stderr)
        return 2

    try:
        import pymysql
    except ImportError:
        print("[error] 未安装 pymysql: python -m pip install pymysql", file=sys.stderr)
        return 2

    conn = pymysql.connect(host=args.host, port=args.port, user=args.user,
                           password=args.password or "", database=args.database,
                           charset="utf8mb4", autocommit=False,
                           connect_timeout=10, write_timeout=120)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            print("[conn] server version:", cur.fetchone()[0])
            for stmt in read_schema():
                cur.execute(stmt)
            conn.commit()
            print("[ddl] ok: geo_benchmark_domain, geo_cn_brand")

            if args.check_only:
                for t in ("geo_benchmark_domain", "geo_cn_brand"):
                    cur.execute("SELECT COUNT(*) FROM %s" % t)
                    print("[check] %s rows=%d" % (t, cur.fetchone()[0]))
                return 0

            targets = []
            if args.only in ("all", "benchmark"):
                targets.append(("geo_benchmark_domain", SQL_BENCHMARK, bench))
            if args.only in ("all", "cn"):
                targets.append(("geo_cn_brand", SQL_CN, cn))

            if args.replace:
                for table, _s, _r in targets:
                    cur.execute("TRUNCATE TABLE %s" % table)
                conn.commit()
                print("[load] truncated:", [t for t, _s, _r in targets])
            else:
                for table, _s, _r in targets:
                    cur.execute("SELECT COUNT(*) FROM %s" % table)
                    n = int(cur.fetchone()[0])
                    if n > 0:
                        print("[abort] %s 已有 %d 行且未加 --replace；本引擎不强制主键唯一，重复导入会产生重复行"
                              % (table, n), file=sys.stderr)
                        return 3

            for table, sql, rows in targets:
                total = 0
                for i in range(0, len(rows), args.batch_size):
                    chunk = rows[i:i + args.batch_size]
                    cur.executemany(sql, chunk)
                    conn.commit()
                    total += len(chunk)
                    print("[load] %s %d/%d" % (table, total, len(rows)))

            for table, _sql, _rows in targets:
                cur.execute("SELECT COUNT(*) FROM %s" % table)
                print("[verify] %s rows=%s" % (table, cur.fetchone()[0]))
    finally:
        conn.close()
    print("[done]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
