//! Process-local counters exposed as Prometheus text on /metrics.

use std::sync::atomic::{AtomicU64, Ordering};

#[derive(Default)]
pub struct Metrics {
    pub requests: AtomicU64,
    pub upstream_errors: AtomicU64,
    pub cache_hit_tokens: AtomicU64,
    pub cache_miss_tokens: AtomicU64,
    pub prefix_changes: AtomicU64,
    pub aborted_streams: AtomicU64,
    pub search_queries: AtomicU64,
    pub search_filtered: AtomicU64,
    pub search_errors: AtomicU64,
    pub snapshot_bytes: AtomicU64,
}

impl Metrics {
    pub fn inc_requests(&self) {
        self.requests.fetch_add(1, Ordering::Relaxed);
    }

    pub fn inc_upstream_errors(&self) {
        self.upstream_errors.fetch_add(1, Ordering::Relaxed);
    }

    pub fn add_usage(&self, hit: u64, miss: u64) {
        if hit > 0 {
            self.cache_hit_tokens.fetch_add(hit, Ordering::Relaxed);
        }
        if miss > 0 {
            self.cache_miss_tokens.fetch_add(miss, Ordering::Relaxed);
        }
    }

    pub fn inc_prefix_changes(&self) {
        self.prefix_changes.fetch_add(1, Ordering::Relaxed);
    }

    pub fn inc_aborted_streams(&self) {
        self.aborted_streams.fetch_add(1, Ordering::Relaxed);
    }

    pub fn inc_search_queries(&self) {
        self.search_queries.fetch_add(1, Ordering::Relaxed);
    }

    pub fn add_search_filtered(&self, count: u64) {
        if count > 0 {
            self.search_filtered.fetch_add(count, Ordering::Relaxed);
        }
    }

    pub fn inc_search_errors(&self) {
        self.search_errors.fetch_add(1, Ordering::Relaxed);
    }

    pub fn add_snapshot_bytes(&self, bytes: u64) {
        if bytes > 0 {
            self.snapshot_bytes.fetch_add(bytes, Ordering::Relaxed);
        }
    }

    pub fn render(&self) -> String {
        let mut out = String::new();
        let counters = [
            (
                "gateway_llm_requests_total",
                "LLM proxy requests handled.",
                self.requests.load(Ordering::Relaxed),
            ),
            (
                "gateway_upstream_errors_total",
                "Upstream LLM failures (transport or non-2xx).",
                self.upstream_errors.load(Ordering::Relaxed),
            ),
            (
                "gateway_cache_hit_tokens_total",
                "Prompt tokens reported as cache hits.",
                self.cache_hit_tokens.load(Ordering::Relaxed),
            ),
            (
                "gateway_cache_miss_tokens_total",
                "Prompt tokens reported as cache misses.",
                self.cache_miss_tokens.load(Ordering::Relaxed),
            ),
            (
                "gateway_prefix_changes_total",
                "Sessions whose stable prefix fingerprint changed.",
                self.prefix_changes.load(Ordering::Relaxed),
            ),
            (
                "gateway_aborted_streams_total",
                "Streams the client abandoned early.",
                self.aborted_streams.load(Ordering::Relaxed),
            ),
            (
                "gateway_search_queries_total",
                "Scoped search requests handled.",
                self.search_queries.load(Ordering::Relaxed),
            ),
            (
                "gateway_search_filtered_total",
                "Search results dropped by scope filtering.",
                self.search_filtered.load(Ordering::Relaxed),
            ),
            (
                "gateway_search_errors_total",
                "Upstream SearXNG failures.",
                self.search_errors.load(Ordering::Relaxed),
            ),
            (
                "gateway_snapshot_bytes_total",
                "Bytes written into the snapshot store.",
                self.snapshot_bytes.load(Ordering::Relaxed),
            ),
        ];
        for (name, help, value) in counters {
            out.push_str(&format!("# HELP {name} {help}\n"));
            out.push_str(&format!("# TYPE {name} counter\n"));
            out.push_str(&format!("{name} {value}\n"));
        }
        out
    }
}
