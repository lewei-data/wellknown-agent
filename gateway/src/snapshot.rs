//! Content-addressed snapshot store and a dependency-free HTML-to-text helper.

use crate::config::SnapshotConfig;
use crate::models::SnapshotMeta;
use crate::store::Store;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Clone)]
pub struct SnapshotStore {
    root: PathBuf,
    store: Store,
    ttl_days: u32,
    max_bytes: usize,
    quota_bytes: u64,
}

impl SnapshotStore {
    pub fn new(data_dir: &Path, store: Store, cfg: &SnapshotConfig) -> Self {
        Self {
            root: data_dir.join("snapshots"),
            store,
            ttl_days: cfg.ttl_days,
            max_bytes: cfg.max_bytes,
            quota_bytes: cfg.quota_gb.saturating_mul(1024 * 1024 * 1024),
        }
    }

    pub fn max_bytes(&self) -> usize {
        self.max_bytes
    }

    pub fn put_search(
        &self,
        scope_id: &str,
        session_id: &str,
        query: &str,
        results: &[Value],
        diagnostics: &Value,
    ) -> Result<SnapshotMeta, String> {
        let payload = json!({
            "kind": "search",
            "query": query,
            "scope_id": scope_id,
            "session_id": session_id,
            "results": results,
            "diagnostics": diagnostics,
        });
        self.put_bytes(
            "search",
            "application/json",
            scope_id,
            session_id,
            None,
            None,
            None,
            None,
            payload.to_string().as_bytes(),
        )
    }

    #[allow(clippy::too_many_arguments)]
    pub fn put_page(
        &self,
        scope_id: &str,
        session_id: &str,
        url: &str,
        final_url: &str,
        title: &str,
        status: i64,
        mime: &str,
        text: &str,
    ) -> Result<SnapshotMeta, String> {
        self.put_bytes(
            "page",
            mime,
            scope_id,
            session_id,
            Some(url),
            Some(final_url),
            Some(title),
            Some(status),
            text.as_bytes(),
        )
    }

    #[allow(clippy::too_many_arguments)]
    fn put_bytes(
        &self,
        kind: &str,
        mime: &str,
        scope_id: &str,
        session_id: &str,
        url: Option<&str>,
        final_url: Option<&str>,
        title: Option<&str>,
        status: Option<i64>,
        bytes: &[u8],
    ) -> Result<SnapshotMeta, String> {
        let sha = sha256_hex(bytes);
        let ext = if mime.contains("json") {
            "json"
        } else if mime.contains("html") {
            "html"
        } else {
            "txt"
        };
        let rel = format!("{}/{}.{}", &sha[..2], sha, ext);
        let path = self.root.join(&rel);
        if !path.exists() {
            if let Some(parent) = path.parent() {
                fs::create_dir_all(parent)
                    .map_err(|e| format!("create snapshot dir: {e}"))?;
            }
            fs::write(&path, bytes).map_err(|e| format!("write snapshot: {e}"))?;
        }

        let now = now_epoch();
        let meta = SnapshotMeta {
            id: format!("snap_{}", uuid::Uuid::new_v4().simple()),
            kind: kind.to_string(),
            scope_id: scope_id.to_string(),
            session_id: session_id.to_string(),
            url: url.map(str::to_string),
            final_url: final_url.map(str::to_string),
            title: title.map(str::to_string),
            mime: Some(mime.to_string()),
            status,
            bytes: bytes.len() as i64,
            sha256: sha,
            path: rel,
            fetched_at: now,
            expires_at: now + self.ttl_days as i64 * 86_400,
        };
        self.store.insert_snapshot(&meta)?;
        Ok(meta)
    }

    pub fn read(&self, id: &str) -> Result<Option<(SnapshotMeta, Vec<u8>)>, String> {
        let Some(meta) = self.store.get_snapshot_meta(id)? else {
            return Ok(None);
        };
        let path = self.root.join(&meta.path);
        let bytes = fs::read(&path)
            .map_err(|e| format!("read snapshot {}: {e}", path.display()))?;
        Ok(Some((meta, bytes)))
    }

    /// Remove expired rows first, then evict oldest rows until the quota fits.
    pub fn gc(&self) {
        let now = now_epoch();
        if let Ok(items) = self.store.expired_snapshot_ids(now) {
            for (id, path) in items {
                self.remove(&id, &path);
            }
        }
        if self.quota_bytes == 0 {
            return;
        }
        let mut total = self.store.snapshot_total_bytes().unwrap_or(0).max(0) as u64;
        if total <= self.quota_bytes {
            return;
        }
        if let Ok(items) = self.store.oldest_snapshot_ids(1000) {
            for (id, path) in items {
                if total <= self.quota_bytes {
                    break;
                }
                if let Ok(Some(meta)) = self.store.get_snapshot_meta(&id) {
                    total = total.saturating_sub(meta.bytes.max(0) as u64);
                }
                self.remove(&id, &path);
            }
        }
    }

    fn remove(&self, id: &str, path: &str) {
        let _ = self.store.delete_snapshot_meta(id);
        if self.store.count_snapshot_path(path).unwrap_or(0) == 0 {
            let _ = fs::remove_file(self.root.join(path));
        }
    }
}

pub fn now_epoch() -> i64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

pub fn sha256_hex(bytes: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    hasher
        .finalize()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

/// Minimal HTML-to-text conversion. It intentionally avoids third-party
/// parsers: skip script/style blocks, drop tags, decode common entities and
/// collapse whitespace. Good enough for search snapshots and citations.
pub fn html_to_text(html: &str) -> String {
    let mut out = String::with_capacity(html.len() / 2);
    let mut tag = String::new();
    let mut in_tag = false;
    let mut skip: Option<String> = None;
    let mut comment = false;

    for ch in html.chars() {
        if comment {
            tag.push(ch);
            if tag.ends_with("-->") {
                comment = false;
                tag.clear();
            }
            continue;
        }
        if in_tag {
            if ch == '>' {
                in_tag = false;
                let raw = tag.trim();
                let lower = raw.to_ascii_lowercase();
                if lower.starts_with("!--") {
                    // `<!--[-->` / `<!---->` 这类短注释在第一个 `>` 处就结束了，
                    // 判据是已累积的 tag 以 `--` 结尾（即刚读到 `-->`）。
                    // 旧逻辑查 `raw.contains("-->")` 会把 Vue 的注释片段当成
                    // 未闭合注释，吞掉紧随其后的整段导航文本。
                    comment = !raw.ends_with("--");
                } else if let Some(active) = skip.clone() {
                    let close = format!("/{active}");
                    if lower.starts_with(&close) {
                        skip = None;
                    }
                } else {
                    let name = lower
                        .trim_start_matches('/')
                        .split_whitespace()
                        .next()
                        .unwrap_or("")
                        .trim_end_matches('/');
                    if name == "script" || name == "style" || name == "noscript" {
                        skip = Some(name.to_string());
                    }
                }
                tag.clear();
                // Tags act as word boundaries: without this, adjacent block
                // elements would concatenate ("Hello" + "world").
                out.push(' ');
            } else {
                tag.push(ch);
            }
            continue;
        }
        if ch == '<' {
            in_tag = true;
            tag.clear();
            continue;
        }
        if skip.is_none() {
            out.push(ch);
        }
    }

    let decoded = decode_entities(&out);
    decoded.split_whitespace().collect::<Vec<_>>().join(" ")
}

pub(crate) fn decode_entities(text: &str) -> String {
    text.replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", "\"")
        .replace("&#39;", "'")
        .replace("&apos;", "'")
        .replace("&mdash;", "-")
        .replace("&ndash;", "-")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strips_tags_and_scripts() {
        let html = "<html><head><style>.a{}</style></head><body><h1>Hello</h1><script>bad()</script><p>world &amp; more</p></body></html>";
        assert_eq!(html_to_text(html), "Hello world & more");
    }

    #[test]
    fn keeps_text_between_vue_comment_fragments() {
        let html = "<nav><span>Main Navigation</span><!--[--><a><span>智能体</span></a><!--]--></nav>";
        assert_eq!(html_to_text(html), "Main Navigation 智能体");
    }

    #[test]
    fn snapshot_roundtrip_and_gc() {
        let dir = std::env::temp_dir().join(format!("gw-snap-{}", uuid::Uuid::new_v4()));
        let store = Store::open(&dir).unwrap();
        let cfg = SnapshotConfig {
            ttl_days: 1,
            max_bytes: 1024,
            quota_gb: 1,
        };
        let snapshots = SnapshotStore::new(&dir, store, &cfg);
        let meta = snapshots
            .put_page("geo", "s1", "https://example.com/a", "https://example.com/a", "A", 200, "text/html", "hello")
            .unwrap();
        let (loaded, bytes) = snapshots.read(&meta.id).unwrap().unwrap();
        assert_eq!(loaded.kind, "page");
        assert_eq!(bytes, b"hello");
        snapshots.gc();
        assert!(snapshots.read(&meta.id).unwrap().is_some());
    }
}
