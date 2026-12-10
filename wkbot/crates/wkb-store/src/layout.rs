//! SEFS directory layout.
//!
//! Everything under one root so that a host only needs a single POSIX mount:
//!
//! ```text
//! <root>/warc/YYYY/MM/DD/seg-<ulid>.warc.zst
//! <root>/warc/YYYY/MM/DD/seg-<ulid>.warc.idx
//! <root>/parquet/page/dt=YYYY-MM-DD/shard=NN/
//! <root>/index/tantivy/shard=NN/
//! <root>/blob/ab/cd/<sha256>
//! ```

use std::path::{Path, PathBuf};

use wkb_core::timeutil;

#[derive(Debug, Clone)]
pub struct Layout {
    root: PathBuf,
}

impl Layout {
    pub fn new(root: impl Into<PathBuf>) -> Self {
        Self { root: root.into() }
    }

    pub fn root(&self) -> &Path {
        &self.root
    }

    pub fn warc_dir(&self, ts_ms: i64) -> PathBuf {
        let (y, m, d) = timeutil::ymd(ts_ms);
        self.root
            .join("warc")
            .join(format!("{:04}", y))
            .join(format!("{:02}", m))
            .join(format!("{:02}", d))
    }

    /// Path without extension, e.g. `<root>/warc/2026/12/11/seg-01J...`.
    pub fn segment_base(&self, ts_ms: i64, seg_id: &str) -> PathBuf {
        self.warc_dir(ts_ms).join(format!("seg-{}", seg_id))
    }

    pub fn segment_path(&self, ts_ms: i64, seg_id: &str) -> PathBuf {
        self.segment_base(ts_ms, seg_id).with_extension("warc.zst")
    }

    pub fn index_path(&self, ts_ms: i64, seg_id: &str) -> PathBuf {
        self.segment_base(ts_ms, seg_id).with_extension("warc.idx")
    }

    pub fn parquet_dir(&self, ts_ms: i64, shard: u16) -> PathBuf {
        let (y, m, d) = timeutil::ymd(ts_ms);
        self.root
            .join("parquet")
            .join("page")
            .join(format!("dt={:04}-{:02}-{:02}", y, m, d))
            .join(format!("shard={:04}", shard))
    }

    pub fn index_dir(&self, shard: u16) -> PathBuf {
        self.root
            .join("index")
            .join("tantivy")
            .join(format!("shard={:04}", shard))
    }

    pub fn blob_path(&self, sha256: &str) -> PathBuf {
        let a = sha256.get(0..2).unwrap_or("00");
        let b = sha256.get(2..4).unwrap_or("00");
        self.root.join("blob").join(a).join(b).join(sha256)
    }

    /// Create the directory that holds a segment, with parents.
    pub fn ensure_warc_dir(&self, ts_ms: i64) -> std::io::Result<PathBuf> {
        let dir = self.warc_dir(ts_ms);
        std::fs::create_dir_all(&dir)?;
        Ok(dir)
    }

    /// Create the top-level layout. `wkbot --check` and the bootstrap script use
    /// this so a fresh SEFS root is usable without a first crawl.
    pub fn ensure_dirs(&self) -> std::io::Result<()> {
        for sub in ["warc", "index/tantivy", "parquet/page", "blob"] {
            std::fs::create_dir_all(self.root.join(sub))?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paths_are_date_partitioned() {
        let l = Layout::new("/mnt/sefs/wkbot");
        let ms = 1_704_067_200_000; // 2024-01-01
        assert_eq!(
            l.segment_path(ms, "01ABC"),
            PathBuf::from("/mnt/sefs/wkbot/warc/2024/01/01/seg-01ABC.warc.zst")
        );
        assert_eq!(
            l.index_path(ms, "01ABC"),
            PathBuf::from("/mnt/sefs/wkbot/warc/2024/01/01/seg-01ABC.warc.idx")
        );
        assert!(l
            .parquet_dir(ms, 7)
            .ends_with("parquet/page/dt=2024-01-01/shard=0007"));
        assert!(l.blob_path("abcdef").ends_with("blob/ab/cd/abcdef"));
    }
}
