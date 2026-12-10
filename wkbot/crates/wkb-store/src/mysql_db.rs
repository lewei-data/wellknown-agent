//! RPDSQL (MySQL protocol) implementation of [`MetaDb`].
//!
//! Deliberate choices:
//! * epoch milliseconds in BIGINT columns — no timezone, no fractional-second
//!   dialect differences;
//! * short single-row statements for `sealed` / `committed`;
//! * positional `?` placeholders only (the driver rejects named params in
//!   positional queries, and mixing the two is an easy way to ship a bug);
//! * page rows inserted in chunks, idempotent via `(seg_id, seq)`.

use mysql::prelude::*;
use mysql::{Pool, Value};

use crate::manifest::{MetaDb, PageRow, Result, SegmentRow, StoreError};

pub struct MysqlDb {
    pool: Pool,
}

impl MysqlDb {
    pub fn connect(dsn: &str) -> Result<Self> {
        let pool = Pool::new(dsn).map_err(db_err)?;
        Ok(Self { pool })
    }

    fn conn(&self) -> Result<mysql::PooledConn> {
        self.pool.get_conn().map_err(db_err)
    }
}

impl MetaDb for MysqlDb {
    fn register_open(&mut self, row: &SegmentRow) -> Result<()> {
        let mut c = self.conn()?;
        c.exec_drop(
            "INSERT INTO segment_manifest \
             (seg_id, kind, path, bytes, records, crc32, first_at, last_at, state, owner) \
             VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) \
             ON DUPLICATE KEY UPDATE path = VALUES(path), state = 'open'",
            (
                &row.seg_id,
                &row.kind,
                &row.path,
                row.bytes as i64,
                row.records,
                row.crc32 as i64,
                row.first_at,
                row.last_at,
                "open",
                &row.owner,
            ),
        )
        .map_err(db_err)
    }

    fn seal(&mut self, row: &SegmentRow) -> Result<()> {
        let mut c = self.conn()?;
        c.exec_drop(
            "UPDATE segment_manifest SET bytes = ?, records = ?, crc32 = ?, \
             first_at = ?, last_at = ?, state = 'sealed' WHERE seg_id = ?",
            (
                row.bytes as i64,
                row.records,
                row.crc32 as i64,
                row.first_at,
                row.last_at,
                &row.seg_id,
            ),
        )
        .map_err(db_err)
    }

    fn insert_pages(&mut self, pages: &[PageRow]) -> Result<()> {
        if pages.is_empty() {
            return Ok(());
        }
        let mut c = self.conn()?;
        for chunk in pages.chunks(1000) {
            let placeholders = "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)";
            let sql = format!(
                "INSERT INTO page_version \
                 (domain, url, url_hash, fetched_at, http_status, mime, bytes, content_sha, ref_sha, \
                  title, lang, text_len, simhash, flags, seg_id, seq, seg_offset, seg_len) VALUES {} \
                 ON DUPLICATE KEY UPDATE url = VALUES(url)",
                vec![placeholders; chunk.len()].join(",")
            );
            let mut values: Vec<Value> = Vec::with_capacity(chunk.len() * 18);
            for p in chunk {
                values.push(p.domain.clone().into());
                values.push(p.url.clone().into());
                values.push(p.url_hash.into());
                values.push(p.fetched_at.into());
                values.push(p.http_status.into());
                values.push(p.mime.clone().into());
                values.push((p.bytes as i64).into());
                values.push(p.content_sha.clone().into());
                values.push(p.ref_sha.clone().into());
                values.push(p.title.clone().into());
                values.push(p.lang.clone().into());
                values.push((p.text_len as i64).into());
                values.push(p.simhash.into());
                values.push((p.flags as i64).into());
                values.push(p.seg_id.clone().into());
                values.push((p.seq as i64).into());
                values.push((p.seg_offset as i64).into());
                values.push((p.seg_len as i64).into());
            }
            c.exec_drop(sql, values).map_err(db_err)?;
        }
        Ok(())
    }

    fn mark_committed(&mut self, seg_id: &str) -> Result<()> {
        let mut c = self.conn()?;
        c.exec_drop(
            "UPDATE segment_manifest SET state = 'committed' WHERE seg_id = ? AND state = 'sealed'",
            (seg_id,),
        )
        .map_err(db_err)
    }

    fn list_open(&mut self, older_than_ms: i64) -> Result<Vec<SegmentRow>> {
        let mut c = self.conn()?;
        c.exec_map(
            "SELECT seg_id, kind, path, bytes, records, crc32, first_at, last_at, state, owner \
             FROM segment_manifest WHERE state = 'open' AND first_at < ? ORDER BY first_at",
            (older_than_ms,),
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
        .map_err(db_err)
    }

    fn mark_gc(&mut self, seg_id: &str) -> Result<()> {
        let mut c = self.conn()?;
        c.exec_drop(
            "UPDATE segment_manifest SET state = 'gc' WHERE seg_id = ?",
            (seg_id,),
        )
        .map_err(db_err)
    }

    fn ping(&mut self) -> Result<()> {
        let mut c = self.conn()?;
        c.query_drop("SELECT 1").map_err(db_err)
    }
}

fn db_err(e: mysql::Error) -> StoreError {
    StoreError::Msg(format!("rpdsql: {e}"))
}
