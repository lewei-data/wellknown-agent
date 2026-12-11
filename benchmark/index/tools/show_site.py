"""调试用：查看某站点当日的原始特征。用法: python tools/inspect.py 100hires.com"""
import json
import sqlite3
import sys
import pathlib

DB = pathlib.Path(__file__).resolve().parent.parent / "var" / "wkindex.db"
con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row
host = sys.argv[1] if len(sys.argv) > 1 else "100hires.com"
print("== obs / ==")
for r in con.execute("select obs_date,status,err,ttfb_ms,bytes,final_url from obs where site_id=? and path='/' order by obs_date desc limit 3", (host,)):
    print(dict(r))
print("== features ==")
for r in con.execute("select obs_date,kind,data from feature where site_id=? order by obs_date desc limit 20", (host,)):
    print(r["obs_date"], r["kind"], r["data"][:400])
print("== score ==")
for r in con.execute("select obs_date,l1,l2,l3,l1_json,l2_json,l3_json from score where site_id=? order by obs_date desc limit 1", (host,)):
    print(dict(r))
