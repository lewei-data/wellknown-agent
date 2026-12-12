//! RPDSQL (MySQL protocol) implementation of [`MetaDb`].
//!
//! What RPDSQL 5.0.2 actually does (probed 2026-12-11):
//! * accepts the MySQL handshake and plain `query`/text protocol;
//! * rejects prepared statements (`Packets out of sync`), so every statement
//!   here is rendered as text with properly escaped literals;
//! * does not answer `SELECT @@max_allowed_packet`, so the driver must be told
//!   the value up front or it reports a generic "Could not setup connection";
//! * parses but does **not enforce** PRIMARY KEY / UNIQUE KEY, so idempotency
//!   is delete-then-insert per segment, never `ON DUPLICATE KEY`;
//! * normalises `BIGINT UNSIGNED` to signed `BIGINT`, so 64-bit hashes are
//!   stored as their two's-complement `i64` bit pattern.

use mysql::prelude::*;
use mysql::{Conn, Opts, OptsBuilder, Value};

use crate::manifest::{MetaDb, PageRow, Result, SegmentRow, StoreError};

/// One connection per worker. P0 writes come from a single process per host;
/// a pool adds failure modes without buying anything yet.
pub struct MysqlDb {
    conn: Conn,
}

impl MysqlDb {
    pub fn connect(dsn: &str) -> Result<Self> {
        let opts = Opts::from_url(dsn).map_err(|e| StoreError::Msg(format!("dsn: {e}")))?;
        let explicit_max = opts.get_max_allowed_packet();
        let mut builder = OptsBuilder::from_opts(opts);
        if explicit_max.is_none() {
            builder = builder.max_allowed_packet(Some(64 * 1024 * 1024));
        }
        let conn =
            Conn::new(builder).map_err(|e| StoreError::Msg(format!("rpdsql connect: {e}")))?;
        Ok(Self { conn })
    }
}

/// SQL string literal with the driver's escaping (handles quotes/backslashes).
fn lit(v: &str) -> String {
    Value::from(v).as_sql(false)
}

fn lit_opt(v: &Option<String>) -> String {
    match v {
        Some(s) => lit(s),
        None => "NULL".to_string(),
    }
}

impl MetaDb for MysqlDb {
    fn register_open(&mut self, row: &SegmentRow) -> Result<()> {
        let c = &mut self.conn;
        // No unique enforcement: clear any stale row for this seg_id first.
        c.query_drop(format!(
            "DELETE FROM segment_manifest WHERE seg_id = {}",
            lit(&row.seg_id)
        ))
        .map_err(db_err)?;
        c.query_drop(format!(
            "INSERT INTO segment_manifest \
             (seg_id, kind, path, bytes, records, crc32, first_at, last_at, state, owner) \
             VALUES ({}, {}, {}, {}, {}, {}, {}, {}, 'open', {})",
            lit(&row.seg_id),
            lit(&row.kind),
            lit(&row.path),
            row.bytes,
            row.records,
            row.crc32,
            row.first_at,
            row.last_at,
            lit(&row.owner),
        ))
        .map_err(db_err)
    }

    fn seal(&mut self, row: &SegmentRow) -> Result<()> {
        self.conn
            .query_drop(format!(
                "UPDATE segment_manifest SET bytes = {}, records = {}, crc32 = {}, \
                 first_at = {}, last_at = {}, state = 'sealed' WHERE seg_id = {}",
                row.bytes,
                row.records,
                row.crc32,
                row.first_at,
                row.last_at,
                lit(&row.seg_id),
            ))
            .map_err(db_err)
    }

    fn insert_pages(&mut self, pages: &[PageRow]) -> Result<()> {
        if pages.is_empty() {
            return Ok(());
        }
        let c = &mut self.conn;
        // Manifest stays `sealed` until mark_committed, so a crash halfway
        // through this replay simply clears and re-inserts the same segment.
        c.query_drop(format!(
            "DELETE FROM page_version WHERE seg_id = {}",
            lit(&pages[0].seg_id)
        ))
        .map_err(db_err)?;

        for chunk in pages.chunks(500) {
            let rows: Vec<String> = chunk
                .iter()
                .map(|p| {
                    format!(
                        "({}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {})",
                        lit(&p.domain),
                        lit(&p.url),
                        p.url_hash as i64,
                        p.fetched_at,
                        p.http_status,
                        lit(&p.mime),
                        p.bytes,
                        lit(&p.content_sha),
                        lit_opt(&p.ref_sha),
                        lit(&p.title),
                        lit(&p.lang),
                        p.text_len,
                        p.simhash as i64,
                        p.flags,
                        lit(&p.seg_id),
                        p.seq,
                        p.seg_offset,
                        p.seg_len,
                    )
                })
                .collect();
            c.query_drop(format!(
                "INSERT INTO page_version \
                 (domain, url, url_hash, fetched_at, http_status, mime, bytes, content_sha, ref_sha, \
                  title, lang, text_len, simhash, flags, seg_id, seq, seg_offset, seg_len) VALUES {}",
                rows.join(",")
            ))
            .map_err(db_err)?;
        }
        Ok(())
    }

    fn mark_committed(&mut self, seg_id: &str) -> Result<()> {
        // RPDSQL only supports `col OP value` in WHERE; keep it to one predicate.
        self.conn
            .query_drop(format!(
                "UPDATE segment_manifest SET state = 'committed' WHERE seg_id = {}",
                lit(seg_id)
            ))
            .map_err(db_err)
    }

    fn list_open(&mut self, older_than_ms: i64) -> Result<Vec<SegmentRow>> {
        // Filtering on first_at happens in Rust for the same reason.
        let mut rows: Vec<SegmentRow> = self
            .conn
            .query_map(
                "SELECT seg_id, kind, path, bytes, records, crc32, first_at, last_at, state, owner \
                 FROM segment_manifest WHERE state = 'open' ORDER BY first_at",
                |(seg_id, kind, path, bytes, records, crc32, first_at, last_at, state, owner): (
                    String,
                    String,
                    String,
                    i64,
                    u32,
                    i64,
                    i64,
                    i64,
                    String,
                    String,
                )| SegmentRow {
                    seg_id,
                    kind,
                    path,
                    bytes: bytes.max(0) as u64,
                    records,
                    crc32: crc32.max(0) as u32,
                    first_at,
                    last_at,
                    state,
                    owner,
                },
            )
            .map_err(db_err)?;
        rows.retain(|r| r.first_at < older_than_ms);
        Ok(rows)
    }

    fn mark_gc(&mut self, seg_id: &str) -> Result<()> {
        self.conn
            .query_drop(format!(
                "UPDATE segment_manifest SET state = 'gc' WHERE seg_id = {}",
                lit(seg_id)
            ))
            .map_err(db_err)
    }

    fn ping(&mut self) -> Result<()> {
        // `SELECT 1` only proves the handshake; it passes even when the account
        // has USAGE but no table grants. Read the schema marker so --check also
        // proves the DDL is visible and SELECT is actually allowed.
        self.conn
            .query_drop("SELECT v FROM wkb_meta WHERE k = 'schema_version'")
            .map_err(db_err)
    }
}

fn db_err(e: mysql::Error) -> StoreError {
    StoreError::Msg(format!("rpdsql: {e}"))
}
