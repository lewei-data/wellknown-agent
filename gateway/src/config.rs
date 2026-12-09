//! Gateway configuration (Phase 1).
//!
//! Only the LLM proxy is wired in Phase 1. Search/session fields are kept in
//! the example config so Phase 2 can add them without reshaping the file.

use serde::Deserialize;
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};

fn default_listen() -> String {
    "0.0.0.0:9150".to_string()
}
fn default_data_dir() -> String {
    "data".to_string()
}
fn default_timeout() -> u64 {
    600
}
fn default_max_body_mb() -> usize {
    16
}
fn default_max_concurrent() -> usize {
    64
}
fn default_ttl_days() -> u32 {
    90
}

#[derive(Debug, Clone, Deserialize)]
pub struct Config {
    #[serde(default = "default_listen")]
    pub listen: String,
    #[serde(default = "default_data_dir")]
    pub data_dir: String,
    /// Admin Bearer token for /v1/sessions and /metrics. Empty means open.
    #[serde(default)]
    pub admin_token: Option<String>,
    /// Optional env var that holds the admin token, used when admin_token is empty.
    #[serde(default)]
    pub admin_token_env: Option<String>,
    #[serde(default)]
    pub llm: LlmConfig,
    #[serde(default)]
    pub search: SearchConfig,
    #[serde(default)]
    pub session: SessionConfig,
}

#[derive(Debug, Clone, Deserialize)]
pub struct LlmConfig {
    /// Path tokens accepted by /g/<token>/... . Empty means "accept any token"
    /// (local development only).
    #[serde(default)]
    pub path_tokens: Vec<String>,
    #[serde(default)]
    pub default_model: String,
    #[serde(default)]
    pub models: HashMap<String, ModelConfig>,
    #[serde(default = "default_timeout")]
    pub timeout_seconds: u64,
    #[serde(default = "default_max_body_mb")]
    pub max_body_mb: usize,
    /// 同时处理的 LLM 代理请求上限，超出后短暂等待再返回 503，避免阻塞线程池被占满。
    #[serde(default = "default_max_concurrent")]
    pub max_concurrent: usize,
}

impl Default for LlmConfig {
    fn default() -> Self {
        Self {
            path_tokens: Vec::new(),
            default_model: String::new(),
            models: HashMap::new(),
            timeout_seconds: default_timeout(),
            max_body_mb: default_max_body_mb(),
            max_concurrent: default_max_concurrent(),
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
pub struct ModelConfig {
    pub base_url: String,
    /// "passthrough" forwards the caller's Authorization header; "env" uses
    /// the key from `api_key_env`.
    #[serde(default)]
    pub auth: String,
    #[serde(default)]
    pub api_key_env: Option<String>,
    #[serde(default)]
    pub cache: CacheConfig,
}

#[derive(Debug, Clone, Deserialize)]
pub struct CacheConfig {
    /// "openai" or "anthropic".
    #[serde(default)]
    pub mode: String,
    #[serde(default = "default_true")]
    pub prompt_cache_key: bool,
    /// Anthropic-style cache_control breakpoints. Off by default because the
    /// model provider may reject the field.
    #[serde(default)]
    pub cache_control: bool,
}

fn default_true() -> bool {
    true
}

impl Default for CacheConfig {
    fn default() -> Self {
        Self {
            mode: "openai".to_string(),
            prompt_cache_key: true,
            cache_control: false,
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
pub struct SessionConfig {
    #[serde(default = "default_ttl_days")]
    pub ttl_days: u32,
    /// 是否允许管理员触发会话预热（复用首轮 messages 发一次 max_tokens=1 请求）。
    #[serde(default)]
    pub warm_enabled: bool,
}

impl Default for SessionConfig {
    fn default() -> Self {
        Self {
            ttl_days: default_ttl_days(),
            warm_enabled: false,
        }
    }
}

fn default_site_clauses() -> usize {
    8
}
fn default_search_max_concurrent() -> usize {
    32
}
fn default_snapshot_ttl_days() -> u32 {
    30
}
fn default_snapshot_max_bytes() -> usize {
    2_000_000
}
fn default_snapshot_quota_gb() -> u64 {
    20
}
fn default_scopes_file() -> String {
    "scopes.json".to_string()
}

#[derive(Debug, Clone, Deserialize)]
pub struct SearchConfig {
    #[serde(default)]
    pub enabled: bool,
    #[serde(default)]
    pub searxng_base_url: String,
    #[serde(default = "default_site_clauses")]
    pub max_site_clauses: usize,
    #[serde(default)]
    pub snapshot: SnapshotConfig,
    #[serde(default)]
    pub snapshot_proxy: Option<String>,
    #[serde(default = "default_scopes_file")]
    pub scopes_file: String,
    /// 同时处理的搜索请求上限，超出后短暂等待再返回 503。
    #[serde(default = "default_search_max_concurrent")]
    pub max_concurrent: usize,
}

impl Default for SearchConfig {
    fn default() -> Self {
        Self {
            enabled: false,
            searxng_base_url: String::new(),
            max_site_clauses: default_site_clauses(),
            snapshot: SnapshotConfig::default(),
            snapshot_proxy: None,
            scopes_file: default_scopes_file(),
            max_concurrent: default_search_max_concurrent(),
        }
    }
}

#[derive(Debug, Clone, Deserialize)]
pub struct SnapshotConfig {
    #[serde(default = "default_snapshot_ttl_days")]
    pub ttl_days: u32,
    #[serde(default = "default_snapshot_max_bytes")]
    pub max_bytes: usize,
    #[serde(default = "default_snapshot_quota_gb")]
    pub quota_gb: u64,
}

impl Default for SnapshotConfig {
    fn default() -> Self {
        Self {
            ttl_days: default_snapshot_ttl_days(),
            max_bytes: default_snapshot_max_bytes(),
            quota_gb: default_snapshot_quota_gb(),
        }
    }
}

impl Config {
    pub fn load(path: &Path) -> Result<Self, String> {
        let raw = fs::read_to_string(path)
            .map_err(|e| format!("read config {}: {e}", path.display()))?;
        let mut cfg: Config =
            serde_json::from_str(&raw).map_err(|e| format!("parse config: {e}"))?;

        if let Some(env_name) = cfg.admin_token_env.clone() {
            if cfg.admin_token.as_deref().unwrap_or("").is_empty() {
                if let Ok(token) = std::env::var(&env_name) {
                    if !token.trim().is_empty() {
                        cfg.admin_token = Some(token);
                    }
                }
            }
        }

        // Resolve data_dir relative to the config file so the service can be
        // started from any working directory.
        let base = path.parent().unwrap_or_else(|| Path::new("."));
        let data_dir = PathBuf::from(&cfg.data_dir);
        if data_dir.is_relative() {
            cfg.data_dir = base.join(data_dir).to_string_lossy().to_string();
        }

        let scopes_file = PathBuf::from(&cfg.search.scopes_file);
        if scopes_file.is_relative() {
            cfg.search.scopes_file = base.join(scopes_file).to_string_lossy().to_string();
        }

        if cfg.llm.models.is_empty() {
            return Err("llm.models is empty: at least one model is required".to_string());
        }
        if cfg.llm.default_model.is_empty() {
            cfg.llm.default_model = cfg
                .llm
                .models
                .keys()
                .next()
                .cloned()
                .unwrap_or_default();
        }
        Ok(cfg)
    }
}
