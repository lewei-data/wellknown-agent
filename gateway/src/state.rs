//! Shared application state.

use crate::config::Config;
use crate::metrics::Metrics;
use crate::ratelimit::RateLimiter;
use crate::search::FetchedPage;
use crate::snapshot::SnapshotStore;
use crate::store::Store;
use crate::ttl_cache::TimedCache;
use serde_json::Value;
use std::sync::Arc;
use tokio::sync::Semaphore;

pub struct AppState {
    pub cfg: Arc<Config>,
    pub store: Store,
    pub snapshots: SnapshotStore,
    pub metrics: Arc<Metrics>,
    pub agent: ureq::Agent,
    pub page_agent: ureq::Agent,
    /// 限制同时进行的 LLM 代理请求，避免上游阻塞占满阻塞线程池。
    pub llm_permits: Arc<Semaphore>,
    /// 限制同时进行的搜索请求。
    pub search_permits: Arc<Semaphore>,
    /// `/v1/tools/search` 的响应缓存。
    pub search_cache: TimedCache<Value>,
    /// 页面抓取缓存（含失败结果），避免同一 URL 反复回源。
    pub page_cache: TimedCache<Result<FetchedPage, String>>,
    pub search_limiter: RateLimiter,
    pub fetch_limiter: RateLimiter,
    pub domain_limiter: RateLimiter,
}
