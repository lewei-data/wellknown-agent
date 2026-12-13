//! SQLite store for the Phase 1 session archive.
//!
//! WellKnown remains the authoritative session store. This archive keeps the
//! inference-side copy: prefix fingerprints, per-turn usage/cache numbers and
//! enough request context to debug prefix churn after the fact.

use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::fs;
use std::path::Path;
use std::sync::{Arc, Mutex};

use crate::models::{Scope, SnapshotMeta};

#[derive(Clone)]
pub struct Store {
    conn: Arc<Mutex<Connection>>,
}

pub struct TurnRecord {
    pub session_id: String,
    pub model: String,
    pub prefix_fp: String,
    pub request_fp: String,
    pub status: u16,
    pub usage_json: Option<String>,
    pub cache_hit: u64,
    pub cache_miss: u64,
    pub latency_ms: u64,
    pub aborted: bool,
    pub request_json: Option<String>,
    pub response_text: Option<String>,
}

pub struct RecordOutcome {
    pub prefix_changed: bool,
}

const SCHEMA: &str = r#"
PRAGMA journal_mode=WAL;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS sessions (
  id             TEXT PRIMARY KEY,
  model          TEXT NOT NULL DEFAULT '',
  created_at     TEXT NOT NULL,
  last_seen_at   TEXT NOT NULL,
  prefix_fp      TEXT NOT NULL DEFAULT '',
  prefix_changes INTEGER NOT NULL DEFAULT 0,
  turn_count     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS turns (
  id            TEXT PRIMARY KEY,
  session_id    TEXT NOT NULL,
  seq           INTEGER NOT NULL,
  ts            TEXT NOT NULL,
  request_fp    TEXT NOT NULL DEFAULT '',
  status        INTEGER NOT NULL DEFAULT 0,
  usage_json    TEXT,
  cache_hit     INTEGER NOT NULL DEFAULT 0,
  cache_miss    INTEGER NOT NULL DEFAULT 0,
  latency_ms    INTEGER NOT NULL DEFAULT 0,
  aborted       INTEGER NOT NULL DEFAULT 0,
  request_json  TEXT,
  response_text TEXT
);

CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id, seq);

CREATE TABLE IF NOT EXISTS scopes (
  id               TEXT PRIMARY KEY,
  token            TEXT NOT NULL UNIQUE,
  name             TEXT NOT NULL DEFAULT '',
  domains          TEXT NOT NULL DEFAULT '[]',
  mode             TEXT NOT NULL DEFAULT 'strict',
  allow_subdomains INTEGER NOT NULL DEFAULT 1,
  www_equivalent   INTEGER NOT NULL DEFAULT 1,
  max_results      INTEGER NOT NULL DEFAULT 10,
  snapshot_depth   INTEGER NOT NULL DEFAULT 3,
  fallback         TEXT NOT NULL DEFAULT 'none',
  enabled          INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS snapshots (
  id         TEXT PRIMARY KEY,
  kind       TEXT NOT NULL,
  scope_id   TEXT NOT NULL DEFAULT '',
  session_id TEXT NOT NULL DEFAULT '',
  url        TEXT,
  final_url  TEXT,
  title      TEXT,
  mime       TEXT,
  status     INTEGER,
  bytes      INTEGER NOT NULL DEFAULT 0,
  sha256     TEXT NOT NULL DEFAULT '',
  path       TEXT NOT NULL,
  fetched_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_snapshots_expires ON snapshots(expires_at);
"#;

impl Store {
    pub fn open(data_dir: &Path) -> Result<Self, String> {
        fs::create_dir_all(data_dir)
            .map_err(|e| format!("create data dir {}: {e}", data_dir.display()))?;
        let db_path = data_dir.join("gateway.sqlite3");
        let conn = Connection::open(&db_path)
            .map_err(|e| format!("open sqlite {}: {e}", db_path.display()))?;
        conn.execute_batch(SCHEMA)
            .map_err(|e| format!("init schema: {e}"))?;
        Ok(Self {
            conn: Arc::new(Mutex::new(conn)),
        })
    }

    fn lock(&self) -> Result<std::sync::MutexGuard<'_, Connection>, String> {
        self.conn
            .lock()
            .map_err(|_| "sqlite mutex poisoned".to_string())
    }

    pub fn record_turn(&self, turn: &TurnRecord) -> Result<RecordOutcome, String> {
        let mut conn = self.lock()?;
        let tx = conn.transaction().map_err(|e| e.to_string())?;

        let previous: Option<String> = tx
            .query_row(
                "SELECT prefix_fp FROM sessions WHERE id = ?1",
                params![turn.session_id],
                |row| row.get(0),
            )
            .optional()
            .map_err(|e| e.to_string())?;

        let prefix_changed = previous
            .as_deref()
            .map(|old| !old.is_empty() && !turn.prefix_fp.is_empty() && old != turn.prefix_fp)
            .unwrap_or(false);

        tx.execute(
            "INSERT INTO sessions (id, model, created_at, last_seen_at, prefix_fp, prefix_changes, turn_count)
             VALUES (?1, ?2, datetime('now'), datetime('now'), ?3, ?4, 1)
             ON CONFLICT(id) DO UPDATE SET
               model = excluded.model,
               last_seen_at = datetime('now'),
               prefix_fp = excluded.prefix_fp,
               prefix_changes = sessions.prefix_changes + excluded.prefix_changes,
               turn_count = sessions.turn_count + 1",
            params![
                turn.session_id,
                turn.model,
                turn.prefix_fp,
                if prefix_changed { 1 } else { 0 }
            ],
        )
        .map_err(|e| e.to_string())?;

        let seq: i64 = tx
            .query_row(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM turns WHERE session_id = ?1",
                params![turn.session_id],
                |row| row.get(0),
            )
            .map_err(|e| e.to_string())?;

        tx.execute(
            "INSERT INTO turns
               (id, session_id, seq, ts, request_fp, status, usage_json,
                cache_hit, cache_miss, latency_ms, aborted, request_json, response_text)
             VALUES (?1, ?2, ?3, datetime('now'), ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)",
            params![
                uuid::Uuid::new_v4().to_string(),
                turn.session_id,
                seq,
                turn.request_fp,
                turn.status,
                turn.usage_json,
                turn.cache_hit as i64,
                turn.cache_miss as i64,
                turn.latency_ms as i64,
                if turn.aborted { 1 } else { 0 },
                turn.request_json,
                turn.response_text,
            ],
        )
        .map_err(|e| e.to_string())?;

        tx.commit().map_err(|e| e.to_string())?;
        Ok(RecordOutcome { prefix_changed })
    }

    pub fn list_sessions(&self) -> Result<Vec<Value>, String> {
        let conn = self.lock()?;
        let mut stmt = conn
            .prepare(
                "SELECT id, model, created_at, last_seen_at, prefix_changes, turn_count
                 FROM sessions ORDER BY last_seen_at DESC LIMIT 100",
            )
            .map_err(|e| e.to_string())?;
        let rows = stmt
            .query_map([], |row| {
                Ok(json!({
                    "id": row.get::<_, String>(0)?,
                    "model": row.get::<_, String>(1)?,
                    "created_at": row.get::<_, String>(2)?,
                    "last_seen_at": row.get::<_, String>(3)?,
                    "prefix_changes": row.get::<_, i64>(4)?,
                    "turn_count": row.get::<_, i64>(5)?,
                }))
            })
            .map_err(|e| e.to_string())?;

        let mut out = Vec::new();
        for row in rows {
            out.push(row.map_err(|e| e.to_string())?);
        }
        Ok(out)
    }

    pub fn export_session(&self, session_id: &str) -> Result<Option<Value>, String> {
        let conn = self.lock()?;
        let session = conn
            .query_row(
                "SELECT id, model, created_at, last_seen_at, prefix_fp, prefix_changes, turn_count
                 FROM sessions WHERE id = ?1",
                params![session_id],
                |row| {
                    Ok(json!({
                        "id": row.get::<_, String>(0)?,
                        "model": row.get::<_, String>(1)?,
                        "created_at": row.get::<_, String>(2)?,
                        "last_seen_at": row.get::<_, String>(3)?,
                        "prefix_fp": row.get::<_, String>(4)?,
                        "prefix_changes": row.get::<_, i64>(5)?,
                        "turn_count": row.get::<_, i64>(6)?,
                    }))
                },
            )
            .optional()
            .map_err(|e| e.to_string())?;

        let Some(session) = session else {
            return Ok(None);
        };

        let mut stmt = conn
            .prepare(
                "SELECT seq, ts, request_fp, status, usage_json, cache_hit, cache_miss,
                        latency_ms, aborted, request_json, response_text
                 FROM turns WHERE session_id = ?1 ORDER BY seq ASC",
            )
            .map_err(|e| e.to_string())?;
        let rows = stmt
            .query_map(params![session_id], |row| {
                Ok(json!({
                    "seq": row.get::<_, i64>(0)?,
                    "ts": row.get::<_, String>(1)?,
                    "request_fp": row.get::<_, String>(2)?,
                    "status": row.get::<_, i64>(3)?,
                    "usage": row.get::<_, Option<String>>(4)?
                        .and_then(|s| serde_json::from_str::<Value>(&s).ok()),
                    "cache_hit": row.get::<_, i64>(5)?,
                    "cache_miss": row.get::<_, i64>(6)?,
                    "latency_ms": row.get::<_, i64>(7)?,
                    "aborted": row.get::<_, i64>(8)? != 0,
                    "request": row.get::<_, Option<String>>(9)?
                        .and_then(|s| serde_json::from_str::<Value>(&s).ok()),
                    "response_text": row.get::<_, Option<String>>(10)?,
                }))
            })
            .map_err(|e| e.to_string())?;

        let mut turns = Vec::new();
        for row in rows {
            turns.push(row.map_err(|e| e.to_string())?);
        }

        Ok(Some(json!({
            "schema_version": 1,
            "session": session,
            "turns": turns,
        })))
    }

    pub fn delete_session(&self, session_id: &str) -> Result<bool, String> {
        let mut conn = self.lock()?;
        let tx = conn.transaction().map_err(|e| e.to_string())?;
        let deleted = tx
            .execute("DELETE FROM sessions WHERE id = ?1", params![session_id])
            .map_err(|e| e.to_string())?;
        tx.execute("DELETE FROM turns WHERE session_id = ?1", params![session_id])
            .map_err(|e| e.to_string())?;
        tx.commit().map_err(|e| e.to_string())?;
        Ok(deleted > 0)
    }

    /// 删除超过 TTL 的会话，并清理失去会话归属的轮次；返回删除的会话数。
    pub fn purge_expired_sessions(&self, ttl_days: u32) -> Result<usize, String> {
        let conn = self.lock()?;
        let cutoff = format!("-{} days", ttl_days.max(1));
        let deleted = conn
            .execute(
                "DELETE FROM sessions WHERE last_seen_at < datetime('now', ?1)",
                [cutoff],
            )
            .map_err(|e| format!("purge sessions: {e}"))?;
        conn.execute(
            "DELETE FROM turns WHERE session_id NOT IN (SELECT id FROM sessions)",
            [],
        )
        .map_err(|e| format!("purge turns: {e}"))?;
        Ok(deleted)
    }

    /// 读取会话首轮的原始请求体，供预热接口复用 messages。
    pub fn first_turn_request(&self, session_id: &str) -> Result<Option<String>, String> {
        let conn = self.lock()?;
        conn.query_row(
            "SELECT request_json FROM turns \
             WHERE session_id = ?1 AND request_json IS NOT NULL \
             ORDER BY seq ASC LIMIT 1",
            [session_id],
            |row| row.get::<_, Option<String>>(0),
        )
        .optional()
        .map_err(|e| format!("first turn: {e}"))
        .map(|row| row.flatten())
    }

    pub fn upsert_scope(&self, scope: &Scope) -> Result<(), String> {
        let domains = serde_json::to_string(&scope.domains).map_err(|e| e.to_string())?;
        let conn = self.lock()?;
        conn.execute(
            "INSERT INTO scopes
               (id, token, name, domains, mode, allow_subdomains, www_equivalent,
                max_results, snapshot_depth, fallback, enabled)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)
             ON CONFLICT(id) DO UPDATE SET
               token = excluded.token,
               name = excluded.name,
               domains = excluded.domains,
               mode = excluded.mode,
               allow_subdomains = excluded.allow_subdomains,
               www_equivalent = excluded.www_equivalent,
               max_results = excluded.max_results,
               snapshot_depth = excluded.snapshot_depth,
               fallback = excluded.fallback,
               enabled = excluded.enabled",
            params![
                scope.id,
                scope.token,
                scope.name,
                domains,
                scope.mode,
                if scope.allow_subdomains { 1 } else { 0 },
                if scope.www_equivalent { 1 } else { 0 },
                scope.max_results as i64,
                scope.snapshot_depth as i64,
                scope.fallback,
                if scope.enabled { 1 } else { 0 },
            ],
        )
        .map_err(|e| e.to_string())?;
        Ok(())
    }

    pub fn get_scope_by_token(&self, token: &str) -> Result<Option<Scope>, String> {
        let conn = self.lock()?;
        conn.query_row(
            "SELECT id, token, name, domains, mode, allow_subdomains, www_equivalent,
                    max_results, snapshot_depth, fallback, enabled
             FROM scopes WHERE token = ?1 AND enabled = 1",
            params![token],
            scope_from_row,
        )
        .optional()
        .map_err(|e| e.to_string())
    }

    pub fn insert_snapshot(&self, meta: &SnapshotMeta) -> Result<(), String> {
        let conn = self.lock()?;
        conn.execute(
            "INSERT INTO snapshots
               (id, kind, scope_id, session_id, url, final_url, title, mime,
                status, bytes, sha256, path, fetched_at, expires_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14)",
            params![
                meta.id,
                meta.kind,
                meta.scope_id,
                meta.session_id,
                meta.url,
                meta.final_url,
                meta.title,
                meta.mime,
                meta.status,
                meta.bytes,
                meta.sha256,
                meta.path,
                meta.fetched_at,
                meta.expires_at,
            ],
        )
        .map_err(|e| e.to_string())?;
        Ok(())
    }

    pub fn get_snapshot_meta(&self, id: &str) -> Result<Option<SnapshotMeta>, String> {
        let conn = self.lock()?;
        conn.query_row(
            "SELECT id, kind, scope_id, session_id, url, final_url, title, mime,
                    status, bytes, sha256, path, fetched_at, expires_at
             FROM snapshots WHERE id = ?1",
            params![id],
            |row| {
                Ok(SnapshotMeta {
                    id: row.get(0)?,
                    kind: row.get(1)?,
                    scope_id: row.get(2)?,
                    session_id: row.get(3)?,
                    url: row.get(4)?,
                    final_url: row.get(5)?,
                    title: row.get(6)?,
                    mime: row.get(7)?,
                    status: row.get(8)?,
                    bytes: row.get(9)?,
                    sha256: row.get(10)?,
                    path: row.get(11)?,
                    fetched_at: row.get(12)?,
                    expires_at: row.get(13)?,
                })
            },
        )
        .optional()
        .map_err(|e| e.to_string())
    }

    pub fn expired_snapshot_ids(&self, now: i64) -> Result<Vec<(String, String)>, String> {
        let conn = self.lock()?;
        let mut stmt = conn
            .prepare("SELECT id, path FROM snapshots WHERE expires_at < ?1 LIMIT 500")
            .map_err(|e| e.to_string())?;
        let rows = stmt
            .query_map(params![now], |row| Ok((row.get(0)?, row.get(1)?)))
            .map_err(|e| e.to_string())?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row.map_err(|e| e.to_string())?);
        }
        Ok(out)
    }

    pub fn oldest_snapshot_ids(&self, limit: usize) -> Result<Vec<(String, String)>, String> {
        let conn = self.lock()?;
        let mut stmt = conn
            .prepare("SELECT id, path FROM snapshots ORDER BY fetched_at ASC LIMIT ?1")
            .map_err(|e| e.to_string())?;
        let rows = stmt
            .query_map(params![limit as i64], |row| Ok((row.get(0)?, row.get(1)?)))
            .map_err(|e| e.to_string())?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row.map_err(|e| e.to_string())?);
        }
        Ok(out)
    }

    pub fn delete_snapshot_meta(&self, id: &str) -> Result<(), String> {
        let conn = self.lock()?;
        conn.execute("DELETE FROM snapshots WHERE id = ?1", params![id])
            .map_err(|e| e.to_string())?;
        Ok(())
    }

    pub fn snapshot_total_bytes(&self) -> Result<i64, String> {
        let conn = self.lock()?;
        conn.query_row("SELECT COALESCE(SUM(bytes), 0) FROM snapshots", [], |row| {
            row.get(0)
        })
        .map_err(|e| e.to_string())
    }

    pub fn count_snapshot_path(&self, path: &str) -> Result<i64, String> {
        let conn = self.lock()?;
        conn.query_row(
            "SELECT COUNT(*) FROM snapshots WHERE path = ?1",
            params![path],
            |row| row.get(0),
        )
        .map_err(|e| e.to_string())
    }
}

fn scope_from_row(row: &rusqlite::Row<'_>) -> rusqlite::Result<Scope> {
    let domains_json: String = row.get(3)?;
    let domains: Vec<String> = serde_json::from_str(&domains_json).unwrap_or_default();
    Ok(Scope {
        id: row.get(0)?,
        token: row.get(1)?,
        name: row.get(2)?,
        domains,
        mode: row.get(4)?,
        allow_subdomains: row.get::<_, i64>(5)? != 0,
        www_equivalent: row.get::<_, i64>(6)? != 0,
        max_results: row.get::<_, i64>(7)? as usize,
        snapshot_depth: row.get::<_, i64>(8)? as usize,
        fallback: row.get(9)?,
        enabled: row.get::<_, i64>(10)? != 0,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir() -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("agent-gateway-test-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn records_and_exports_turns() {
        let dir = temp_dir();
        let store = Store::open(&dir).unwrap();
        let turn = TurnRecord {
            session_id: "s1".into(),
            model: "m".into(),
            prefix_fp: "fp1".into(),
            request_fp: "req1".into(),
            status: 200,
            usage_json: Some(r#"{"prompt_tokens":10}"#.into()),
            cache_hit: 8,
            cache_miss: 2,
            latency_ms: 120,
            aborted: false,
            request_json: Some(r#"{"messages":[]}"#.into()),
            response_text: Some("ok".into()),
        };
        let first = store.record_turn(&turn).unwrap();
        assert!(!first.prefix_changed);

        let second = store.record_turn(&TurnRecord {
            prefix_fp: "fp2".into(),
            ..turn
        })
        .unwrap();
        assert!(second.prefix_changed);

        let exported = store.export_session("s1").unwrap().unwrap();
        assert_eq!(exported["session"]["turn_count"], 2);
        assert_eq!(exported["session"]["prefix_changes"], 1);
        assert_eq!(exported["turns"].as_array().unwrap().len(), 2);
    }

    #[test]
    fn purges_sessions_past_ttl() {
        let dir = temp_dir();
        let store = Store::open(&dir).unwrap();
        store
            .record_turn(&TurnRecord {
                session_id: "old".into(),
                model: "m".into(),
                prefix_fp: "fp".into(),
                request_fp: "req".into(),
                status: 200,
                usage_json: None,
                cache_hit: 0,
                cache_miss: 0,
                latency_ms: 1,
                aborted: false,
                request_json: None,
                response_text: None,
            })
            .unwrap();
        {
            let conn = store.lock().unwrap();
            conn.execute(
                "UPDATE sessions SET last_seen_at = datetime('now', '-100 days') WHERE id = 'old'",
                [],
            )
            .unwrap();
        }
        assert_eq!(store.purge_expired_sessions(90).unwrap(), 1);
        assert!(store.export_session("old").unwrap().is_none());
    }
}
