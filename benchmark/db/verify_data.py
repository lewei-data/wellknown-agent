#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""两批扫描数据的入库一致性校验（DB vs CSV）。

用法：python verify_data.py
"""
import csv
import io
import os

import pymysql

HOST = os.getenv('RPD_HOST', '192.168.31.207')
PORT = int(os.getenv('RPD_PORT', '13316'))
USER = os.getenv('RPD_USER', 'wkbot')
PWD = os.getenv('RPD_PASSWORD', '12345678')
DB = os.getenv('RPD_DB', 'wkbot')
BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data')


def norm(v):
    return '' if v is None else str(v).strip()


c = pymysql.connect(host=HOST, port=PORT, user=USER, password=PWD, database=DB,
                    charset='utf8mb4', connect_timeout=10)
cur = c.cursor()

for t in ('geo_benchmark_domain', 'geo_cn_brand'):
    cur.execute('SHOW CREATE TABLE ' + t)
    ddl = cur.fetchone()[0]
    for line in ddl.splitlines():
        s = line.strip()
        if s.startswith('`captured`') or s.startswith('`checked_at`'):
            print('[ddl] %s: %s' % (t, s))

cur.execute('SELECT host FROM geo_benchmark_domain')
bench_db = set(r[0] for r in cur.fetchall())
cur.execute('SELECT host FROM geo_cn_brand')
cn_db = set(r[0] for r in cur.fetchall())
with io.open(os.path.join(BASE, 'geo_aeo_a2a_3000.csv'), encoding='utf-8-sig', newline='') as f:
    bench_csv = set(r['host'].strip() for r in csv.DictReader(f))
with io.open(os.path.join(BASE, 'cn_brands_probe.csv'), encoding='utf-8-sig', newline='') as f:
    cn_csv = set(r['host'].strip() for r in csv.DictReader(f))
print('[benchmark] csv=%d db=%d 缺失=%d 多出=%d' % (len(bench_csv), len(bench_db),
                                                    len(bench_csv - bench_db), len(bench_db - bench_csv)))
print('[cn_brand ] csv=%d db=%d 缺失=%d 多出=%d' % (len(cn_csv), len(cn_db),
                                                    len(cn_csv - cn_db), len(cn_db - cn_csv)))

cur.execute('SELECT id,host,sources,probe_kind,probe_ms,captured,verified_at FROM geo_benchmark_domain')
db = {int(r[0]): tuple(norm(x) for x in r[1:]) for r in cur.fetchall()}
diff = 0
with io.open(os.path.join(BASE, 'geo_aeo_a2a_3000.csv'), encoding='utf-8-sig', newline='') as f:
    for row in csv.DictReader(f):
        exp = (norm(row['host']), norm(row['sources']), norm(row['probe_kind']), norm(row['probe_ms']),
               norm(row['captured'])[:10], norm(row['verified_at']).replace('T', ' ')[:19])
        if db.get(int(row['id'])) != exp:
            diff += 1
            if diff <= 3:
                print('   diff id=%s exp=%s got=%s' % (row['id'], exp, db.get(int(row['id']))))
print('[benchmark] 逐行差异 =', diff)

cur.execute('SELECT brand,host,dns_ok,llms_ok,card_ok,checked_at FROM geo_cn_brand')
cn_map = {norm(r[1]): (norm(r[0]), norm(r[2]), norm(r[3]), norm(r[4]), norm(r[5])) for r in cur.fetchall()}
cn_diff = 0
with io.open(os.path.join(BASE, 'cn_brands_probe.csv'), encoding='utf-8-sig', newline='') as f:
    for row in csv.DictReader(f):
        exp = (norm(row['brand']), norm(row['dns_ok']), norm(row['llms_ok']), norm(row['card_ok']),
               norm(row['checked']).replace('T', ' ')[:19])
        if cn_map.get(norm(row['host'])) != exp:
            cn_diff += 1
            if cn_diff <= 3:
                print('   cn diff host=%s exp=%s got=%s' % (row['host'], exp, cn_map.get(norm(row['host']))))
print('[cn_brand] 逐行差异 =', cn_diff)

cur.execute('SELECT COUNT(*) FROM geo_cn_brand WHERE llms_ok = 1')
print('[cn] llms_ok=1 :', cur.fetchone()[0])
cur.execute('SELECT COUNT(*) FROM geo_cn_brand WHERE dns_ok = 0')
print('[cn] dns_ok=0  :', cur.fetchone()[0])
cur.execute('SELECT COUNT(*) FROM geo_cn_brand WHERE card_ok = 1')
print('[cn] card_ok=1 :', cur.fetchone()[0])
cur.execute('SELECT probe_kind, COUNT(*) FROM geo_benchmark_domain GROUP BY probe_kind ORDER BY 2 DESC')
print('[benchmark] probe_kind :', cur.fetchall())
c.close()
