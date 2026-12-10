//! Manifest and page metadata.
//!
//! Visibility model (see docs §10.4): a segment becomes readable only when its
//! row is `committed`. Page rows may be written before that; the commit flag is
//! the single source of truth, which keeps us out of cross-shard transactions.

use std::collections::{HashMap, HashSet};

use thiserror::Error;

#[derive(Debug, Error)]
pub enum StoreError {
    #[error("{0}")]
    Msg(String),
}

pub type Result<T> = std::result::Result<T, StoreError>;

#[derive(Debug, Clone, Default)]
pub struct SegmentRow {
    pub seg_id: String,
    pub kind: String,
    pub path: String,
    pub bytes: u64,
    pub records: u32,
    pub crc32: u32,
    pub first_at: i64,
    pub last_at: i64,
    pub state: String,
    pub owner: String,
}

#[derive(Debug, Clone, Default)]
pub struct PageRow {
    pub domain: String,
    pub url: String,
    pub url_hash: u64,
    pub fetched_at: i64,
    pub http_status: u16,
    pub mime: String,
    pub bytes: u32,
    pub content_sha: String,
    pub ref_sha: Option<String>,
    pub title: String,
    pub lang: String,
    pub text_len: u32,
    pub simhash: u64,
    pub flags: u32,
    pub seg_id: String,
    pub seq: u32,
    pub seg_offset: u64,
    pub seg_len: u32,
}

impl PageRow {
    pub fn key(&self) -> (String, u32) {
        (self.seg_id.clone(), self.seq)
    }
}

pub trait MetaDb: Send {
    fn register_open(&mut self, row: &SegmentRow) -> Result<()>;
    fn seal(&mut self, row: &SegmentRow) -> Result<()>;
    fn insert_pages(&mut self, pages: &[PageRow]) -> Result<()>;
    fn mark_committed(&mut self, seg_id: &str) -> Result<()>;
    fn list_open(&mut self, older_than_ms: i64) -> Result<Vec<SegmentRow>>;
    fn mark_gc(&mut self, seg_id: &str) -> Result<()>;

    /// Cheap liveness probe used by `wkbot --check`. In-memory backends are
    /// always alive; network backends override it with a real round trip.
    fn ping(&mut self) -> Result<()> {
        Ok(())
    }
}

/// In-memory implementation used by unit tests and by `wkbot --url` smoke runs.
#[derive(Debug, Default)]
pub struct MemoryDb {
    segments: HashMap<String, SegmentRow>,
    pages: Vec<PageRow>,
    seen: HashSet<(String, u32)>,
}

impl MemoryDb {
    pub fn pages(&self) -> &[PageRow] {
        &self.pages
    }

    pub fn segment(&self, seg_id: &str) -> Option<&SegmentRow> {
        self.segments.get(seg_id)
    }
}

impl MetaDb for MemoryDb {
    fn register_open(&mut self, row: &SegmentRow) -> Result<()> {
        self.segments.insert(row.seg_id.clone(), row.clone());
        Ok(())
    }

    fn seal(&mut self, row: &SegmentRow) -> Result<()> {
        let seg = self
            .segments
            .entry(row.seg_id.clone())
            .or_insert_with(|| row.clone());
        seg.bytes = row.bytes;
        seg.records = row.records;
        seg.crc32 = row.crc32;
        seg.first_at = row.first_at;
        seg.last_at = row.last_at;
        seg.state = "sealed".to_string();
        Ok(())
    }

    fn insert_pages(&mut self, pages: &[PageRow]) -> Result<()> {
        for p in pages {
            if self.seen.insert(p.key()) {
                self.pages.push(p.clone());
            }
        }
        Ok(())
    }

    fn mark_committed(&mut self, seg_id: &str) -> Result<()> {
        if let Some(s) = self.segments.get_mut(seg_id) {
            s.state = "committed".to_string();
        }
        Ok(())
    }

    fn list_open(&mut self, older_than_ms: i64) -> Result<Vec<SegmentRow>> {
        Ok(self
            .segments
            .values()
            .filter(|s| s.state == "open" && s.first_at < older_than_ms)
            .cloned()
            .collect())
    }

    fn mark_gc(&mut self, seg_id: &str) -> Result<()> {
        if let Some(s) = self.segments.get_mut(seg_id) {
            s.state = "gc".to_string();
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn seg(id: &str) -> SegmentRow {
        SegmentRow {
            seg_id: id.into(),
            kind: "warc".into(),
            path: format!("/tmp/{}.warc.zst", id),
            first_at: 100,
            state: "open".into(),
            owner: "w1".into(),
            ..Default::default()
        }
    }

    #[test]
    fn state_machine_and_idempotent_pages() {
        let mut db = MemoryDb::default();
        db.register_open(&seg("s1")).unwrap();
        assert_eq!(db.list_open(200).unwrap().len(), 1);
        assert_eq!(db.list_open(50).unwrap().len(), 0);

        let mut sealed = seg("s1");
        sealed.state = "sealed".into();
        sealed.records = 2;
        db.seal(&sealed).unwrap();
        assert_eq!(db.segment("s1").unwrap().state, "sealed");

        let page = PageRow {
            seg_id: "s1".into(),
            seq: 1,
            ..Default::default()
        };
        db.insert_pages(std::slice::from_ref(&page)).unwrap();
        db.insert_pages(&[page]).unwrap();
        assert_eq!(db.pages().len(), 1);

        db.mark_committed("s1").unwrap();
        assert_eq!(db.segment("s1").unwrap().state, "committed");
    }
}
