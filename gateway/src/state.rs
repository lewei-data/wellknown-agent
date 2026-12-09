//! Shared application state.

use crate::config::Config;
use crate::metrics::Metrics;
use crate::snapshot::SnapshotStore;
use crate::store::Store;
use std::sync::Arc;

pub struct AppState {
    pub cfg: Arc<Config>,
    pub store: Store,
    pub snapshots: SnapshotStore,
    pub metrics: Arc<Metrics>,
    pub agent: ureq::Agent,
    pub page_agent: ureq::Agent,
}
