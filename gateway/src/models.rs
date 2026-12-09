//! Shared data shapes for the search proxy and snapshot store.

use serde::{Deserialize, Serialize};

fn default_true() -> bool {
    true
}
fn default_mode() -> String {
    "strict".to_string()
}
fn default_max_results() -> usize {
    10
}
fn default_snapshot_depth() -> usize {
    3
}
fn default_fallback() -> String {
    "none".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Scope {
    pub id: String,
    pub token: String,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub domains: Vec<String>,
    #[serde(default = "default_mode")]
    pub mode: String,
    #[serde(default = "default_true")]
    pub allow_subdomains: bool,
    #[serde(default = "default_true")]
    pub www_equivalent: bool,
    #[serde(default = "default_max_results")]
    pub max_results: usize,
    #[serde(default = "default_snapshot_depth")]
    pub snapshot_depth: usize,
    #[serde(default = "default_fallback")]
    pub fallback: String,
    #[serde(default = "default_true")]
    pub enabled: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SearchResult {
    pub title: String,
    pub url: String,
    pub content: String,
    #[serde(
        rename = "publishedDate",
        skip_serializing_if = "Option::is_none",
        default
    )]
    pub published_date: Option<String>,
}

#[derive(Debug, Clone)]
pub struct SnapshotMeta {
    pub id: String,
    pub kind: String,
    pub scope_id: String,
    pub session_id: String,
    pub url: Option<String>,
    pub final_url: Option<String>,
    pub title: Option<String>,
    pub mime: Option<String>,
    pub status: Option<i64>,
    pub bytes: i64,
    pub sha256: String,
    pub path: String,
    pub fetched_at: i64,
    pub expires_at: i64,
}
