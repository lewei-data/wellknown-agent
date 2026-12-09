//! SQLite store for the Phase 1 session archive.
//!
//! MetaHub remains the authoritative session store. This archive keeps the
//! inference-side copy: prefix fingerprints, per-turn usage/cache numbers and
//! enough request context to debug prefix churn after the fact.

use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::fs;
use std::path::Path;
use std::sync::{Arc, Mutex};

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
}
