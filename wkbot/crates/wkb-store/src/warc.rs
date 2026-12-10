//! WARC 1.1 segments with a random-access index.
//!
//! Design: every record is written as an independent zstd frame, so a record can
//! be read back with `seek(offset) + read(len) + decode` without touching the
//! rest of the segment. A 20-byte sidecar entry per record keeps recovery O(n)
//! and costs ~200 KB for a 10k-page segment.

use std::fs::{File, OpenOptions};
use std::io::{BufWriter, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

use crc32fast::Hasher;
use ulid::Ulid;
use wkb_core::timeutil;

use crate::layout::Layout;

/// Flush + fdatasync cadence. Small enough to bound loss, large enough to keep
/// fsync p99 under control.
pub const FLUSH_BYTES: u64 = 4 * 1024 * 1024;
const IDX_ENTRY: usize = 20;

#[derive(Debug, Clone, Default)]
pub struct SegmentInfo {
    pub seg_id: String,
    pub path: String,
    pub bytes: u64,
    pub records: u32,
    pub crc32: u32,
    pub first_at: i64,
    pub last_at: i64,
}

#[derive(Debug, Clone, Copy)]
pub struct Appended {
    pub seq: u32,
    pub offset: u64,
    pub len: u32,
    pub record_crc: u32,
}

#[derive(Debug, Clone)]
pub struct RawRecord {
    pub seq: u32,
    pub offset: u64,
    pub len: u32,
    pub target_uri: String,
    pub status: u16,
    pub content_type: String,
    pub body: Vec<u8>,
}

#[derive(Debug, Clone, Copy)]
pub struct IdxEntry {
    pub offset: u64,
    pub len: u32,
    pub crc: u32,
    pub seq: u32,
}

pub struct WarcWriter {
    path: PathBuf,
    idx_path: PathBuf,
    file: BufWriter<File>,
    idx: BufWriter<File>,
    seg_id: String,
    max_bytes: u64,
    level: i32,
    bytes: u64,
    unflushed: u64,
    records: u32,
    next_seq: u32,
    file_crc: Hasher,
    first_at: i64,
    last_at: i64,
}

impl WarcWriter {
    /// `create_new(true)` gives us O_EXCL semantics on a POSIX filesystem: a
    /// second worker cannot silently append to the same segment.
    pub fn create(
        layout: &Layout,
        ts_ms: i64,
        seg_id: &str,
        max_bytes: u64,
        level: i32,
    ) -> std::io::Result<Self> {
        layout.ensure_warc_dir(ts_ms)?;
        let path = layout.segment_path(ts_ms, seg_id);
        let idx_path = layout.index_path(ts_ms, seg_id);
        let file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&path)?;
        let idx = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&idx_path)?;

        let mut w = Self {
            path,
            idx_path,
            file: BufWriter::with_capacity(256 * 1024, file),
            idx: BufWriter::with_capacity(64 * 1024, idx),
            seg_id: seg_id.to_string(),
            max_bytes,
            level,
            bytes: 0,
            unflushed: 0,
            records: 0,
            next_seq: 1,
            file_crc: Hasher::new(),
            first_at: ts_ms,
            last_at: ts_ms,
        };

        let info = build_warcinfo(seg_id, ts_ms);
        let frame = zstd::encode_all(&info[..], level)?;
        w.file.write_all(&frame)?;
        w.file_crc.update(&frame);
        w.bytes = frame.len() as u64;
        w.unflushed = w.bytes;
        Ok(w)
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn index_path(&self) -> &Path {
        &self.idx_path
    }

    pub fn bytes(&self) -> u64 {
        self.bytes
    }

    pub fn records(&self) -> u32 {
        self.records
    }

    pub fn should_seal(&self) -> bool {
        self.bytes >= self.max_bytes
    }

    pub fn append_response(
        &mut self,
        url: &str,
        status: u16,
        content_type: &str,
        body: &[u8],
        fetched_at: i64,
    ) -> std::io::Result<Appended> {
        let seq = self.next_seq;
        let raw = build_response_record(&self.seg_id, url, status, content_type, body, fetched_at);
        let frame = zstd::encode_all(&raw[..], self.level)?;

        let offset = self.bytes;
        let len = frame.len() as u32;
        let mut h = Hasher::new();
        h.update(&raw);
        let record_crc = h.finalize();

        self.file.write_all(&frame)?;
        self.file_crc.update(&frame);

        let mut entry = [0u8; IDX_ENTRY];
        entry[0..8].copy_from_slice(&offset.to_le_bytes());
        entry[8..12].copy_from_slice(&len.to_le_bytes());
        entry[12..16].copy_from_slice(&record_crc.to_le_bytes());
        entry[16..20].copy_from_slice(&seq.to_le_bytes());
        self.idx.write_all(&entry)?;

        self.bytes += frame.len() as u64;
        self.unflushed += frame.len() as u64;
        self.records += 1;
        self.next_seq += 1;
        self.last_at = fetched_at;
        if self.first_at == 0 || fetched_at < self.first_at {
            self.first_at = fetched_at;
        }

        if self.unflushed >= FLUSH_BYTES {
            self.flush()?;
        }
        Ok(Appended {
            seq,
            offset,
            len,
            record_crc,
        })
    }

    /// Flush userspace buffers and push them to stable storage.
    pub fn flush(&mut self) -> std::io::Result<()> {
        self.file.flush()?;
        self.idx.flush()?;
        self.file.get_ref().sync_data()?;
        self.unflushed = 0;
        Ok(())
    }

    /// Seal the segment. No further appends are possible.
    pub fn seal(mut self) -> std::io::Result<SegmentInfo> {
        self.flush()?;
        let crc32 = self.file_crc.clone().finalize();
        Ok(SegmentInfo {
            seg_id: self.seg_id.clone(),
            path: self.path.to_string_lossy().to_string(),
            bytes: self.bytes,
            records: self.records,
            crc32,
            first_at: self.first_at,
            last_at: self.last_at,
        })
    }
}

impl Drop for WarcWriter {
    fn drop(&mut self) {
        // Best effort: never panic in a destructor, never leave a buffered tail.
        let _ = self.file.flush();
        let _ = self.idx.flush();
        let _ = self.file.get_ref().sync_data();
    }
}

pub fn read_record(path: &Path, offset: u64, len: u32) -> std::io::Result<Vec<u8>> {
    let mut f = File::open(path)?;
    f.seek(SeekFrom::Start(offset))?;
    let mut buf = vec![0u8; len as usize];
    f.read_exact(&mut buf)?;
    zstd::decode_all(&buf[..]).map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))
}

pub fn read_index(idx_path: &Path) -> std::io::Result<Vec<IdxEntry>> {
    let mut f = File::open(idx_path)?;
    let mut buf = Vec::new();
    f.read_to_end(&mut buf)?;
    let mut out = Vec::with_capacity(buf.len() / IDX_ENTRY);
    for chunk in buf.chunks_exact(IDX_ENTRY) {
        let offset = u64::from_le_bytes(chunk[0..8].try_into().unwrap());
        let len = u32::from_le_bytes(chunk[8..12].try_into().unwrap());
        let crc = u32::from_le_bytes(chunk[12..16].try_into().unwrap());
        let seq = u32::from_le_bytes(chunk[16..20].try_into().unwrap());
        out.push(IdxEntry {
            offset,
            len,
            crc,
            seq,
        });
    }
    Ok(out)
}

/// Read every intact record of a sealed/open segment.
pub fn scan_records(path: &Path, idx_path: &Path) -> std::io::Result<Vec<RawRecord>> {
    let entries = read_index(idx_path)?;
    let mut out = Vec::with_capacity(entries.len());
    for e in entries {
        let raw = read_record(path, e.offset, e.len)?;
        if crc32(&raw) != e.crc {
            break;
        }
        if let Some(rec) = parse_record(&raw, e) {
            out.push(rec);
        }
    }
    Ok(out)
}

#[derive(Debug, Clone, Copy, Default)]
pub struct Repair {
    pub valid_records: u32,
    pub valid_bytes: u64,
    pub dropped_bytes: u64,
}

/// Truncate a segment (and its index) to the last complete, CRC-valid record.
/// This is the crash path: a killed process may leave a half-written frame.
pub fn repair(path: &Path, idx_path: &Path) -> std::io::Result<Repair> {
    let file_len = std::fs::metadata(path)?.len();
    let entries = read_index(idx_path).unwrap_or_default();
    let mut good_end = 0u64;
    let mut good = 0u32;

    for e in &entries {
        if e.offset + e.len as u64 > file_len {
            break;
        }
        let Ok(raw) = read_record(path, e.offset, e.len) else {
            break;
        };
        if crc32(&raw) != e.crc {
            break;
        }
        good += 1;
        good_end = e.offset + e.len as u64;
    }

    if good as usize != entries.len() {
        let f = OpenOptions::new().write(true).open(path)?;
        f.set_len(good_end)?;
        f.sync_all()?;
        let i = OpenOptions::new().write(true).open(idx_path)?;
        i.set_len(good as u64 * IDX_ENTRY as u64)?;
        i.sync_all()?;
    }

    Ok(Repair {
        valid_records: good,
        valid_bytes: good_end,
        dropped_bytes: file_len.saturating_sub(good_end),
    })
}

fn crc32(bytes: &[u8]) -> u32 {
    let mut h = Hasher::new();
    h.update(bytes);
    h.finalize()
}

fn build_warcinfo(seg_id: &str, ts_ms: i64) -> Vec<u8> {
    let body = format!(
        "software: WellKnownBot/0.1\r\nformat: WARC File Format 1.1\r\nsegment: {}\r\n",
        seg_id
    );
    let header = format!(
        "WARC/1.1\r\nWARC-Type: warcinfo\r\nWARC-Date: {}\r\nWARC-Record-ID: <urn:uuid:{}>\r\nContent-Type: application/warc-fields\r\nContent-Length: {}\r\n\r\n",
        timeutil::rfc3339_ms(ts_ms),
        Ulid::new(),
        body.len()
    );
    let mut rec = Vec::with_capacity(header.len() + body.len() + 4);
    rec.extend_from_slice(header.as_bytes());
    rec.extend_from_slice(body.as_bytes());
    rec.extend_from_slice(b"\r\n\r\n");
    rec
}

fn build_response_record(
    _seg_id: &str,
    url: &str,
    status: u16,
    content_type: &str,
    body: &[u8],
    fetched_at: i64,
) -> Vec<u8> {
    let http = format!(
        "HTTP/1.1 {} {}\r\nContent-Type: {}\r\nContent-Length: {}\r\n\r\n",
        status,
        reason(status),
        content_type,
        body.len()
    );
    let payload_len = http.len() + body.len();
    let header = format!(
        "WARC/1.1\r\nWARC-Type: response\r\nWARC-Date: {}\r\nWARC-Record-ID: <urn:uuid:{}>\r\nWARC-Target-URI: {}\r\nWARC-Payload-Digest: sha256:{}\r\nContent-Type: application/http; msgtype=response\r\nContent-Length: {}\r\n\r\n",
        timeutil::rfc3339_ms(fetched_at),
        Ulid::new(),
        url,
        wkb_core::url_canon::sha256_hex(body),
        payload_len
    );
    let mut rec = Vec::with_capacity(header.len() + payload_len + 4);
    rec.extend_from_slice(header.as_bytes());
    rec.extend_from_slice(http.as_bytes());
    rec.extend_from_slice(body);
    rec.extend_from_slice(b"\r\n\r\n");
    rec
}

fn parse_record(raw: &[u8], e: IdxEntry) -> Option<RawRecord> {
    let split = find(raw, b"\r\n\r\n")?;
    let header = std::str::from_utf8(&raw[..split]).ok()?;
    let body = &raw[split + 4..];

    let target_uri = header
        .lines()
        .find_map(|l| l.strip_prefix("WARC-Target-URI: "))
        .unwrap_or("")
        .trim()
        .to_string();

    let (status, content_type, payload) = parse_http(body)?;
    Some(RawRecord {
        seq: e.seq,
        offset: e.offset,
        len: e.len,
        target_uri,
        status,
        content_type,
        body: payload.to_vec(),
    })
}

fn parse_http(body: &[u8]) -> Option<(u16, String, &[u8])> {
    let split = find(body, b"\r\n\r\n")?;
    let head = std::str::from_utf8(&body[..split]).ok()?;
    let mut lines = head.lines();
    let first = lines.next()?;
    let status = first.split_whitespace().nth(1)?.parse::<u16>().ok()?;
    let mut content_type = String::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            if k.trim().eq_ignore_ascii_case("content-type") {
                content_type = v.trim().to_string();
            }
        }
    }
    Some((status, content_type, &body[split + 4..]))
}

fn find(haystack: &[u8], needle: &[u8]) -> Option<usize> {
    haystack.windows(needle.len()).position(|w| w == needle)
}

fn reason(status: u16) -> &'static str {
    match status {
        200 => "OK",
        201 => "Created",
        204 => "No Content",
        301 => "Moved Permanently",
        302 => "Found",
        304 => "Not Modified",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        410 => "Gone",
        429 => "Too Many Requests",
        500 => "Internal Server Error",
        502 => "Bad Gateway",
        503 => "Service Unavailable",
        _ => "Unknown",
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmp_dir() -> PathBuf {
        let p = std::env::temp_dir().join(format!("wkb-warc-{}", Ulid::new()));
        std::fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn write_read_and_repair() {
        let dir = tmp_dir();
        let layout = Layout::new(&dir);
        let ms = timeutil::now_ms();
        let mut w = WarcWriter::create(&layout, ms, "01TEST", 1 << 30, 3).unwrap();
        let a = w
            .append_response("https://a.com/", 200, "text/html", b"<html>A</html>", ms)
            .unwrap();
        let b = w
            .append_response(
                "https://a.com/b",
                200,
                "text/html",
                b"<html>B</html>",
                ms + 1,
            )
            .unwrap();
        let info = w.seal().unwrap();
        assert_eq!(info.records, 2);

        let raw = read_record(Path::new(&info.path), b.offset, b.len).unwrap();
        assert!(String::from_utf8_lossy(&raw).contains("<html>B</html>"));

        let records =
            scan_records(Path::new(&info.path), &layout.index_path(ms, "01TEST")).unwrap();
        assert_eq!(records.len(), 2);
        assert_eq!(records[1].target_uri, "https://a.com/b");

        // Chop the tail: the first record must survive, the second be dropped.
        let f = OpenOptions::new().write(true).open(&info.path).unwrap();
        f.set_len(a.offset + a.len as u64 + (b.len as u64 / 2))
            .unwrap();
        drop(f);
        let rep = repair(Path::new(&info.path), &layout.index_path(ms, "01TEST")).unwrap();
        assert_eq!(rep.valid_records, 1);
        assert!(rep.dropped_bytes > 0);
    }
}
