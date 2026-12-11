"""本地时序库：SQLite（WAL），按日分区、只追加，永不覆盖历史观测。"""
from __future__ import annotations

import json
import sqlite3
import threading
from typing import Any, Iterable

from . import config

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;

CREATE TABLE IF NOT EXISTS site (
  site_id       TEXT PRIMARY KEY,
  host          TEXT NOT NULL,
  root          TEXT NOT NULL,
  cohort        TEXT NOT NULL,
  sources       TEXT,
  expected_llms INTEGER DEFAULT 0,
  expected_card INTEGER DEFAULT 0,
  industry      TEXT,
  brand         TEXT,
  stratum       TEXT,
  shard         INTEGER,
  first_seen    TEXT,
  active        INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS artifact_state (
  site_id       TEXT NOT NULL,
  path          TEXT NOT NULL,
  etag          TEXT,
  last_modified TEXT,
  sha           TEXT,
  status        INTEGER,
  fetched_at    TEXT,
  PRIMARY KEY (site_id, path)
);

CREATE TABLE IF NOT EXISTS obs (
  site_id    TEXT NOT NULL,
  obs_date   TEXT NOT NULL,
  path       TEXT NOT NULL,
  status     INTEGER,
  err        TEXT,
  bytes      INTEGER,
  ttfb_ms    INTEGER,
  sha        TEXT,
  changed    INTEGER DEFAULT 0,
  truncated  INTEGER DEFAULT 0,
  final_url  TEXT,
  PRIMARY KEY (site_id, obs_date, path)
);
CREATE INDEX IF NOT EXISTS obs_date_idx ON obs(obs_date);

CREATE TABLE IF NOT EXISTS feature (
  site_id  TEXT NOT NULL,
  obs_date TEXT NOT NULL,
  kind     TEXT NOT NULL,
  data     TEXT NOT NULL,
  PRIMARY KEY (site_id, obs_date, kind)
);

CREATE TABLE IF NOT EXISTS score (
  site_id      TEXT NOT NULL,
  obs_date     TEXT NOT NULL,
  l1           REAL,
  l2           REAL,
  l3           REAL,
  l1_json      TEXT,
  l2_json      TEXT,
  l3_json      TEXT,
  rule_version TEXT,
  PRIMARY KEY (site_id, obs_date)
);

CREATE TABLE IF NOT EXISTS change_event (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  site_id     TEXT NOT NULL,
  path        TEXT NOT NULL,
  obs_date    TEXT NOT NULL,
  kind        TEXT NOT NULL,
  old_sha     TEXT,
  new_sha     TEXT,
  bytes_delta INTEGER,
  summary     TEXT
);
CREATE INDEX IF NOT EXISTS change_date_idx ON change_event(obs_date);

CREATE TABLE IF NOT EXISTS index_daily (
  code     TEXT NOT NULL,
  obs_date TEXT NOT NULL,
  cohort   TEXT NOT NULL,
  scope    TEXT NOT NULL,
  value    REAL,
  mean     REAL,
  n        INTEGER,
  ci_low   REAL,
  ci_high  REAL,
  PRIMARY KEY (code, obs_date, cohort, scope)
);

CREATE TABLE IF NOT EXISTS breadth (
  obs_date TEXT NOT NULL,
  cohort   TEXT NOT NULL,
  scope    TEXT NOT NULL,
  metric   TEXT NOT NULL,
  value    REAL,
  n        INTEGER,
  PRIMARY KEY (obs_date, cohort, scope, metric)
);

CREATE TABLE IF NOT EXISTS meta (
  k TEXT PRIMARY KEY,
  v TEXT
);

CREATE TABLE IF NOT EXISTS run_log (
  run_id     TEXT PRIMARY KEY,
  started_at TEXT,
  ended_at   TEXT,
  obs_date   TEXT,
  sites      INTEGER,
  ok         INTEGER,
  failed     INTEGER,
  note       TEXT
);
"""

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None


def connect(refresh: bool = False) -> sqlite3.Connection:
    global _conn
    if _conn is None or refresh:
        _conn = sqlite3.connect(str(config.DB_PATH), timeout=30, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.executescript(SCHEMA)
    return _conn


def q(sql: str, args: Iterable[Any] = ()) -> list[sqlite3.Row]:
    with _lock:
        return connect().execute(sql, tuple(args)).fetchall()


def one(sql: str, args: Iterable[Any] = ()):
    rows = q(sql, args)
    return rows[0] if rows else None


def x(sql: str, args: Iterable[Any] = ()) -> None:
    with _lock:
        con = connect()
        con.execute(sql, tuple(args))
        con.commit()


def xmany(sql: str, rows: list[tuple]) -> None:
    if not rows:
        return
    with _lock:
        con = connect()
        con.executemany(sql, rows)
        con.commit()


def set_meta(k: str, v: str) -> None:
    x("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", (k, v))


def get_meta(k: str, default: str | None = None) -> str | None:
    r = one("SELECT v FROM meta WHERE k = ?", (k,))
    return r["v"] if r else default


def load_sites(cohort: str = "global", limit: int = 0) -> list[dict]:
    sql = "SELECT * FROM site WHERE active = 1"
    args: list[Any] = []
    if cohort != "all":
        sql += " AND cohort = ?"
        args.append(cohort)
    sql += " ORDER BY site_id"
    if limit:
        sql += " LIMIT ?"
        args.append(limit)
    return [dict(r) for r in q(sql, args)]


def put_obs(row: dict) -> None:
    x(
        """INSERT OR REPLACE INTO obs
           (site_id, obs_date, path, status, err, bytes, ttfb_ms, sha, changed, truncated, final_url)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            row["site_id"], row["obs_date"], row["path"], row.get("status"), row.get("err"),
            row.get("bytes", 0), row.get("ttfb_ms", 0), row.get("sha"), int(row.get("changed", 0)),
            int(row.get("truncated", 0)), row.get("final_url", ""),
        ),
    )


def put_state(row: dict) -> None:
    x(
        """INSERT OR REPLACE INTO artifact_state
           (site_id, path, etag, last_modified, sha, status, fetched_at)
           VALUES (?,?,?,?,?,?,?)""",
        (row["site_id"], row["path"], row.get("etag"), row.get("last_modified"),
         row.get("sha"), row.get("status"), row.get("fetched_at")),
    )


def get_state(site_id: str, path: str):
    return one("SELECT * FROM artifact_state WHERE site_id=? AND path=?", (site_id, path))


def put_feature(site_id: str, obs_date: str, kind: str, data: dict) -> None:
    x("INSERT OR REPLACE INTO feature(site_id, obs_date, kind, data) VALUES (?,?,?,?)",
      (site_id, obs_date, kind, json.dumps(data, ensure_ascii=False, separators=(",", ":"))))


def get_feature(site_id: str, obs_date: str, kind: str):
    r = one("SELECT data FROM feature WHERE site_id=? AND obs_date=? AND kind=?",
            (site_id, obs_date, kind))
    return json.loads(r["data"]) if r else None


def get_feature_recent(site_id: str, obs_date: str, kind: str, days: int = 8):
    r = one(
        """SELECT data, obs_date FROM feature
           WHERE site_id=? AND kind=? AND obs_date<=? AND obs_date>=date(?, ?)
           ORDER BY obs_date DESC LIMIT 1""",
        (site_id, kind, obs_date, obs_date, f"-{days} days"),
    )
    return (json.loads(r["data"]), r["obs_date"]) if r else (None, None)


def add_change(row: dict) -> None:
    x(
        """INSERT INTO change_event(site_id, path, obs_date, kind, old_sha, new_sha, bytes_delta, summary)
           VALUES (?,?,?,?,?,?,?,?)""",
        (row["site_id"], row["path"], row["obs_date"], row["kind"], row.get("old_sha"),
         row.get("new_sha"), row.get("bytes_delta", 0), row.get("summary", "")),
    )


def last_obs_date() -> str | None:
    r = one("SELECT MAX(obs_date) AS d FROM obs")
    return r["d"] if r and r["d"] else None


def date_coverage(obs_date: str) -> dict:
    r = one(
        """SELECT COUNT(DISTINCT site_id) AS sites,
                  SUM(CASE WHEN err IS NULL THEN 1 ELSE 0 END) AS ok,
                  SUM(CASE WHEN err IS NOT NULL THEN 1 ELSE 0 END) AS failed,
                  COUNT(*) AS probes
           FROM obs WHERE obs_date = ?""",
        (obs_date,),
    )
    return dict(r) if r else {}
