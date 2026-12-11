#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""RPDSQL 修复回归用例集（T1-T4 断言 + T5 已知限制探测）。

用法：python verify_fix.py
连接：192.168.31.207:13316 wkbot/12345678（可用环境变量 RPD_HOST/RPD_USER/RPD_PASSWORD/RPD_DB 覆盖）
"""
import os

import pymysql

HOST = os.getenv('RPD_HOST', '192.168.31.207')
PORT = int(os.getenv('RPD_PORT', '13316'))
USER = os.getenv('RPD_USER', 'wkbot')
PWD = os.getenv('RPD_PASSWORD', '12345678')
DB = os.getenv('RPD_DB', 'wkbot')

RESULTS = []


def rec(name, ok, detail=''):
    RESULTS.append((name, ok, detail))
    print('[%s] %s  %s' % ('PASS' if ok else 'FAIL', name, detail))


def info(name, detail=''):
    print('[INFO] %s  %s' % (name, detail))


c = pymysql.connect(host=HOST, port=PORT, user=USER, password=PWD, database=DB,
                    charset='utf8mb4', connect_timeout=8, autocommit=True)
cur = c.cursor()

# ============ T1: NULL 语义 ============
cur.execute('DROP TABLE IF EXISTS zz_fix_null')
cur.execute("""CREATE ROWSTORE TABLE zz_fix_null (
  id INT NOT NULL, d DATE, dt DATETIME, n INT, s VARCHAR(32), PRIMARY KEY (id))""")
cur.execute("INSERT INTO zz_fix_null VALUES (1,'2026-12-11','2026-12-11 10:00:00',100,'a')")
cur.execute("INSERT INTO zz_fix_null VALUES (2,NULL,NULL,NULL,NULL)")
cur.execute("INSERT INTO zz_fix_null (id) VALUES (3)")
cur.execute("INSERT INTO zz_fix_null VALUES (4,'2026-12-13','2026-12-13 11:00:00',400,'d')")

cur.execute('SELECT COUNT(*), COUNT(d), COUNT(dt), COUNT(n), COUNT(s) FROM zz_fix_null')
counts = [int(x) for x in cur.fetchone()]
rec('T1.1 COUNT(col) 排除 NULL（total=4，各列=2）', counts == [4, 2, 2, 2, 2], str(counts))

cur.execute('SELECT id FROM zz_fix_null WHERE d IS NULL ORDER BY id')
ids = [int(r[0]) for r in cur.fetchall()]
rec('T1.2 WHERE d IS NULL 命中 2,3', ids == [2, 3], str(ids))

cur.execute("SELECT id FROM zz_fix_null WHERE s = 'NULL'")
nullstr_hits = [r[0] for r in cur.fetchall()]
rec("T1.3 无 'NULL' 字面量行", nullstr_hits == [], str(nullstr_hits))

cur.execute('SELECT id, d FROM zz_fix_null ORDER BY id')
rows = cur.fetchall()
ok = (str(rows[0][1])[:10] == '2026-12-11' and str(rows[3][1])[:10] == '2026-12-13'
      and all(str(rows[i][1]) in ('', 'None') for i in (1, 2)))
rec('T1.4 DATE 读回为真实日期/空', ok, str(rows))

cur.execute('SELECT HEX(d) FROM zz_fix_null WHERE id = 2')
h = cur.fetchone()[0]
rec("T1.5 NULL 行 HEX 不是 4E554C4C", str(h) != '4E554C4C', str(h))

cur.execute('UPDATE zz_fix_null SET n = NULL WHERE id = 1')
cur.execute('SELECT COUNT(n) FROM zz_fix_null')
n_nn = int(cur.fetchone()[0])
cur.execute('SELECT id FROM zz_fix_null WHERE n IS NULL ORDER BY id')
n_ids = [int(r[0]) for r in cur.fetchall()]
rec('T1.6 UPDATE SET n=NULL 生效', n_nn == 1 and n_ids == [1, 2, 3], 'count=%s ids=%s' % (n_nn, n_ids))

# ============ T2: 关键字前缀列名 ============
cur.execute('DROP TABLE IF EXISTS zz_fix_cols')
cur.execute("""CREATE ROWSTORE TABLE zz_fix_cols (
  id INT NOT NULL, checked_at DATETIME, unique_id VARCHAR(64), check_id INT,
  constraint_id INT, fulltext_id INT, filled_at DATETIME, PRIMARY KEY (id))""")
cur.execute('SHOW COLUMNS FROM zz_fix_cols')
cols = sorted(str(r[0]).lower() for r in cur.fetchall())
expect = sorted(['id', 'checked_at', 'unique_id', 'check_id', 'constraint_id', 'fulltext_id', 'filled_at'])
rec('T2.1 7 列全部创建', cols == expect, str(cols))

cur.execute("INSERT INTO zz_fix_cols VALUES (1,'2026-12-11 09:00:00','u-1',11,22,33,'2026-12-11 09:30:00')")
cur.execute('INSERT INTO zz_fix_cols (id) VALUES (2)')
cur.execute('SELECT id, checked_at, unique_id, check_id, constraint_id, fulltext_id, filled_at '
            'FROM zz_fix_cols ORDER BY id')
r = cur.fetchall()
ok = (str(r[0][1])[:19] == '2026-12-11 09:00:00' and r[0][2] == 'u-1'
      and int(r[0][3]) == 11 and int(r[0][4]) == 22 and int(r[0][5]) == 33
      and str(r[0][6])[:19] == '2026-12-11 09:30:00'
      and all(str(v) in ('', 'None') for v in r[1][1:]))
rec('T2.2 关键字前缀列可读写、空值一致', ok, str(r))

cur.execute("UPDATE zz_fix_cols SET checked_at='2026-12-12 08:00:00', unique_id='u-2' WHERE id=1")
cur.execute('SELECT checked_at, unique_id FROM zz_fix_cols WHERE id=1')
u = cur.fetchone()
rec('T2.3 UPDATE 关键字前缀列生效', str(u[0])[:19] == '2026-12-12 08:00:00' and u[1] == 'u-2', str(u))

# ============ T3: TRUNCATE 后批量可见性 ============
cur.execute('DROP TABLE IF EXISTS zz_fix_trunc')
cur.execute('CREATE ROWSTORE TABLE zz_fix_trunc (id INT NOT NULL, v VARCHAR(32), PRIMARY KEY (id))')
INS = 'INSERT INTO zz_fix_trunc (id, v) VALUES (%s, %s)'


def batch(start, n=500):
    cur.executemany(INS, [(i, 'v%04d' % i) for i in range(start, start + n)])


def cnt():
    cur.execute('SELECT COUNT(*) FROM zz_fix_trunc')
    return int(cur.fetchone()[0])


batch(1)
rec('T3.1 首插 500 可见', cnt() == 500, 'count=%d' % cnt())
cur.execute('TRUNCATE TABLE zz_fix_trunc')
rec('T3.2 TRUNCATE 归零', cnt() == 0, 'count=%d' % cnt())
seq = []
for k in range(4):
    batch(1 + k * 500)
    seq.append(cnt())
rec('T3.3 TRUNCATE 后 4 批×500 逐批可见', seq == [500, 1000, 1500, 2000], str(seq))
cur.execute('SELECT MIN(id), MAX(id), COUNT(DISTINCT id) FROM zz_fix_trunc')
mm = [int(float(x)) for x in cur.fetchone()]
rec('T3.4 范围/去重 1/2000/2000', mm == [1, 2000, 2000], str(mm))

# ============ T4: DML 回归 ============
cur.execute('DROP TABLE IF EXISTS zz_fix_dml')
cur.execute('CREATE ROWSTORE TABLE zz_fix_dml (id INT NOT NULL, g VARCHAR(8), n INT, PRIMARY KEY (id))')
cur.executemany('INSERT INTO zz_fix_dml (id, g, n) VALUES (%s, %s, %s)',
                [(i, 'a' if i % 2 else 'b', i * 10) for i in range(1, 21)])
cur.execute('SELECT COUNT(*) FROM zz_fix_dml')
rec('T4.1 INSERT 20 行', int(cur.fetchone()[0]) == 20, '')
cur.execute("UPDATE zz_fix_dml SET n = 999 WHERE g = 'a'")
ur = cur.rowcount
cur.execute("SELECT COUNT(*) FROM zz_fix_dml WHERE g='a' AND n = 999")
rec('T4.2 UPDATE WHERE 命中 10 行', ur == 10 and int(cur.fetchone()[0]) == 10, 'rowcount=%s' % ur)
cur.execute('DELETE FROM zz_fix_dml WHERE id <= 5')
dr = cur.rowcount
cur.execute('SELECT COUNT(*) FROM zz_fix_dml')
rec('T4.3 DELETE WHERE 删 5 行', dr == 5 and int(cur.fetchone()[0]) == 15, 'rowcount=%s' % dr)

# ============ T5: 已知限制探测（不计入 PASS） ============
cur.execute('DROP TABLE IF EXISTS zz_fix_lim')
cur.execute('CREATE ROWSTORE TABLE zz_fix_lim (id INT NOT NULL, v VARCHAR(8), PRIMARY KEY (id))')
cur.execute("INSERT INTO zz_fix_lim VALUES (1,'a')")
dup_blocked = False
try:
    cur.execute("INSERT INTO zz_fix_lim VALUES (1,'b')")
except Exception:
    dup_blocked = True
cur.execute('SELECT COUNT(*) FROM zz_fix_lim')
dup_rows = int(cur.fetchone()[0])
info('T5.1 主键唯一约束', '拦截' if dup_blocked else '未拦截，重复 id 落成 %d 行' % dup_rows)

expr_ok = False
try:
    cur.execute('UPDATE zz_fix_lim SET v = CONCAT(v, v) WHERE id = 1')
    expr_ok = True
except Exception as e:
    info('T5.2 UPDATE SET 表达式', '不支持：%s' % str(e)[:90])
if expr_ok:
    info('T5.2 UPDATE SET 表达式', '支持')

for t in ('zz_fix_null', 'zz_fix_cols', 'zz_fix_trunc', 'zz_fix_dml', 'zz_fix_lim'):
    cur.execute('DROP TABLE IF EXISTS ' + t)
print('[cleanup] 测试表已删除')
c.close()

print('\n===== 汇总 =====')
passed = sum(1 for _, ok, _ in RESULTS if ok)
print('%d/%d PASS' % (passed, len(RESULTS)))
for name, ok, detail in RESULTS:
    if not ok:
        print('  FAILED:', name, detail)
