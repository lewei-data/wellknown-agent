//! Shared application state.

use crate::config::Config;
use crate::metrics::Metrics;
use crate::snapshot::SnapshotStore;
use crate::store::Store;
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
}
