//! Storage plane for WellKnownBot: SEFS (POSIX) layout, WARC segments, index
//! sidecar and the RPDSQL manifest.

pub mod layout;
pub mod manifest;
pub mod warc;

#[cfg(feature = "mysql")]
pub mod mysql_db;

pub use layout::Layout;
pub use manifest::{MetaDb, PageRow, SegmentRow};
pub use warc::{Appended, RawRecord, SegmentInfo, WarcWriter};

/// ULID for segment ids: lexicographically sortable by time, no coordination.
pub fn new_segment_id() -> String {
    ulid::Ulid::new().to_string()
}
