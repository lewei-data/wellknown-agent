//! agent-gateway: Rust context gateway for wellknown-agent (Phase 1).
//!
//! Phase 1 serves an OpenAI-compatible reverse proxy (`/g/<token>/v1/*`) with
//! prompt-cache routing plus a session archive exposed on `/v1/sessions`.

mod cache;
mod config;
mod http;
mod llm;
mod metrics;
mod models;
mod page;
mod rank;
mod ratelimit;
mod search;
mod search_api;
mod search_core;
mod snapshot;
mod state;
mod store;
mod tools_api;
mod ttl_cache;

use config::Config;
use metrics::Metrics;
use models::Scope;
use snapshot::SnapshotStore;
use state::AppState;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;
use store::Store;

#[tokio::main]
async fn main() {
    env_logger::Builder::from_env(
        env_logger::Env::default().default_filter_or("info"),
    )
    .init();

    let config_path = parse_config_path();
    let cfg = match Config::load(&config_path) {
        Ok(cfg) => cfg,
        Err(err) => {
            eprintln!("agent-gateway: {err}");
            std::process::exit(1);
        }
    };
    let cfg = Arc::new(cfg);

    if let Err(err) = validate_config(&cfg) {
        eprintln!("agent-gateway: 配置校验失败：{err}");
        std::process::exit(1);
    }

    let store = match Store::open(std::path::Path::new(&cfg.data_dir)) {
        Ok(store) => store,
        Err(err) => {
            eprintln!("agent-gateway: {err}");
            std::process::exit(1);
        }
    };

    let agent = ureq::AgentBuilder::new()
        .timeout_connect(Duration::from_secs(30))
        .timeout_read(Duration::from_secs(cfg.llm.timeout_seconds.max(1)))
        .timeout_write(Duration::from_secs(30))
        .build();

    let mut page_builder = ureq::AgentBuilder::new()
        // 快照页走 208 上的 tinyproxy；代理会主动断开空闲连接，
        // 复用连接池里的旧 socket 会导致 “timed out reading response”。
        .max_idle_connections(0)
        .max_idle_connections_per_host(0)
        .timeout_connect(Duration::from_secs(30))
        .timeout_read(Duration::from_secs(cfg.llm.timeout_seconds.max(1)))
        .timeout_write(Duration::from_secs(30));
    if let Some(proxy_url) = cfg
        .search
        .snapshot_proxy
        .as_deref()
        .filter(|value| !value.is_empty())
    {
        match ureq::Proxy::new(proxy_url) {
            Ok(proxy) => page_builder = page_builder.proxy(proxy),
            Err(err) => {
                eprintln!("agent-gateway: invalid snapshot_proxy {proxy_url}: {err}");
                std::process::exit(1);
            }
        }
    }
    let page_agent = page_builder.build();

    if let Err(err) = seed_scopes(&cfg, &store) {
        log::warn!("seed scopes failed: {err}");
    }
    let snapshots = SnapshotStore::new(
        std::path::Path::new(&cfg.data_dir),
        store.clone(),
        &cfg.search.snapshot,
    );
    snapshots.gc();

    match store.purge_expired_sessions(cfg.session.ttl_days) {
        Ok(0) => {}
        Ok(count) => log::info!("purged {count} expired sessions"),
        Err(err) => log::warn!("purge expired sessions failed: {err}"),
    }
    let scheduler_store = store.clone();

    let state = Arc::new(AppState {
        cfg: cfg.clone(),
        store,
        snapshots,
        metrics: Arc::new(Metrics::default()),
        agent,
        page_agent,
        llm_permits: Arc::new(tokio::sync::Semaphore::new(cfg.llm.max_concurrent.max(1))),
        search_permits: Arc::new(tokio::sync::Semaphore::new(
            cfg.search.max_concurrent.max(1),
        )),
        search_cache: crate::ttl_cache::TimedCache::new(),
        page_cache: crate::ttl_cache::TimedCache::new(),
        search_limiter: crate::ratelimit::RateLimiter::new(cfg.tools.search_qps),
        fetch_limiter: crate::ratelimit::RateLimiter::new(cfg.tools.fetch_qps),
        domain_limiter: crate::ratelimit::RateLimiter::new(cfg.tools.domain_qps),
    });

    let app = http::router(state.clone());
    spawn_session_gc(scheduler_store, cfg.session.ttl_days);
    spawn_snapshot_gc(state.snapshots.clone());
    let listener = match tokio::net::TcpListener::bind(&cfg.listen).await {
        Ok(listener) => listener,
        Err(err) => {
            eprintln!("agent-gateway: bind {} failed: {err}", cfg.listen);
            std::process::exit(1);
        }
    };

    log::info!(
        "agent-gateway {} listening on {} (data_dir={}, models={})",
        env!("CARGO_PKG_VERSION"),
        cfg.listen,
        cfg.data_dir,
        cfg.llm.models.keys().cloned().collect::<Vec<_>>().join(",")
    );

    if let Err(err) = axum::serve(listener, app)
        .with_graceful_shutdown(shutdown_signal())
        .await
    {
        eprintln!("agent-gateway: server error: {err}");
    }
}

/// 每 24 小时清理一次超过 TTL 的会话，避免 SQLite 无限增长。
fn spawn_session_gc(store: Store, ttl_days: u32) {
    tokio::spawn(async move {
        let mut tick = tokio::time::interval(Duration::from_secs(24 * 60 * 60));
        tick.tick().await;
        loop {
            tick.tick().await;
            match store.purge_expired_sessions(ttl_days) {
                Ok(0) => {}
                Ok(count) => log::info!("purged {count} expired sessions"),
                Err(err) => log::warn!("purge expired sessions failed: {err}"),
            }
        }
    });
}

/// 每小时清理一次过期快照并按配额淘汰，避免长期运行后磁盘无限增长。
fn spawn_snapshot_gc(snapshots: SnapshotStore) {
    tokio::spawn(async move {
        let mut tick = tokio::time::interval(Duration::from_secs(60 * 60));
        tick.tick().await;
        loop {
            tick.tick().await;
            snapshots.gc();
        }
    });
}

/// 启动前拒绝明显不安全的配置，避免裸奔上线。
fn validate_config(cfg: &Config) -> Result<(), String> {
    if cfg.listen.trim().is_empty() {
        return Err("listen 为空".into());
    }
    if cfg.data_dir.trim().is_empty() {
        return Err("data_dir 为空".into());
    }
    if cfg.llm.max_concurrent == 0 {
        return Err("llm.max_concurrent 必须大于 0".into());
    }
    if cfg.search.snapshot.max_bytes == 0 {
        return Err("search.snapshot.max_bytes 必须大于 0".into());
    }
    if cfg.search.enabled && cfg.search.max_site_clauses == 0 {
        return Err("search.max_site_clauses 必须大于 0".into());
    }
    if cfg.search.max_concurrent == 0 {
        return Err("search.max_concurrent 必须大于 0".into());
    }
    let admin = cfg
        .admin_token
        .clone()
        .or_else(|| {
            cfg.admin_token_env
                .as_ref()
                .and_then(|key| std::env::var(key).ok())
        })
        .unwrap_or_default();
    let admin = admin.trim();
    if admin.is_empty() {
        return Err("admin_token 为空，/metrics 与 /v1/sessions 将无鉴权".into());
    }
    if admin == "change-me-admin" {
        return Err("admin_token 仍是示例值".into());
    }
    if cfg.llm.path_tokens.is_empty() {
        return Err("llm.path_tokens 为空，LLM 代理不可用".into());
    }
    if cfg
        .llm
        .path_tokens
        .iter()
        .any(|token| token.contains("change_me"))
    {
        return Err("llm.path_tokens 仍是示例值 change_me".into());
    }
    for (name, model) in &cfg.llm.models {
        if model.base_url.trim().is_empty() {
            return Err(format!("模型 {name} 缺少 base_url"));
        }
    }
    if cfg.search.enabled && cfg.search.searxng_base_url.trim().is_empty() {
        return Err("search.enabled=true 但 searxng_base_url 为空".into());
    }
    if cfg.tools.search_qps == 0 || cfg.tools.fetch_qps == 0 || cfg.tools.domain_qps == 0 {
        return Err("tools 的 QPS 配置必须大于 0".into());
    }
    if cfg.tools.max_count == 0 || cfg.tools.max_count > 50 {
        return Err("tools.max_count 必须在 1–50 之间".into());
    }
    if cfg.tools.enrich_depth == 0 || cfg.tools.enrich_depth > 8 {
        return Err("tools.enrich_depth 必须在 1–8 之间".into());
    }
    if cfg.tools.page_fetch_timeout_seconds == 0 || cfg.tools.page_fetch_timeout_seconds > 60 {
        return Err("tools.page_fetch_timeout_seconds 必须在 1–60 之间".into());
    }
    if cfg.tools.verify.max_evidence == 0 {
        return Err("tools.verify.max_evidence 必须大于 0".into());
    }
    if cfg.tools.verify.llm_enabled {
        let model = if cfg.tools.verify.llm_model.trim().is_empty() {
            cfg.llm.default_model.as_str()
        } else {
            cfg.tools.verify.llm_model.as_str()
        };
        if !cfg.llm.models.contains_key(model) {
            return Err(format!("tools.verify.llm_model={model} 未在 llm.models 中配置"));
        }
    }
    Ok(())
}

fn seed_scopes(cfg: &Config, store: &Store) -> Result<(), String> {    let path = std::path::Path::new(&cfg.search.scopes_file);
    if !path.exists() {
        if cfg.search.enabled {
            return Err(format!(
                "search.enabled=true 但 scopes 文件不存在：{}",
                path.display()
            ));
        }
        log::info!("scopes file not found, skipping seed: {}", path.display());
        return Ok(());
    }
    let raw = std::fs::read_to_string(path)
        .map_err(|e| format!("read scopes {}: {e}", path.display()))?;
    let value: serde_json::Value =
        serde_json::from_str(&raw).map_err(|e| format!("parse scopes: {e}"))?;
    let Some(items) = value.get("scopes").and_then(|v| v.as_array()) else {
        return Err("scopes file must contain a top-level \"scopes\" array".to_string());
    };

    let mut count = 0usize;
    let mut enabled_count = 0usize;
    let mut tokens = std::collections::HashSet::new();
    for item in items {
        let scope = match serde_json::from_value::<Scope>(item.clone()) {
            Ok(scope) => scope,
            Err(err) => {
                log::warn!("invalid scope entry: {err}");
                continue;
            }
        };
        let token = scope.token.trim();
        if token.is_empty() || token.contains("change_me") {
            log::warn!("skip scope {}: token 为空或仍是示例值", scope.id);
            continue;
        }
        if !tokens.insert(token.to_string()) {
            log::warn!("skip scope {}: token 重复", scope.id);
            continue;
        }
        match store.upsert_scope(&scope) {
            Ok(()) => {
                count += 1;
                if scope.enabled {
                    enabled_count += 1;
                }
            }
            Err(err) => log::warn!("upsert scope {} failed: {err}", scope.id),
        }
    }
    log::info!("seeded {count} scopes from {}", path.display());
    if cfg.search.enabled && enabled_count == 0 {
        return Err("scopes 文件中没有启用的 scope".into());
    }
    Ok(())
}

fn parse_config_path() -> PathBuf {    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        if arg == "--config" {
            if let Some(path) = args.next() {
                return PathBuf::from(path);
            }
        } else if let Some(path) = arg.strip_prefix("--config=") {
            return PathBuf::from(path);
        }
    }
    PathBuf::from("config.json")
}

async fn shutdown_signal() {
    let ctrl_c = async {
        let _ = tokio::signal::ctrl_c().await;
    };

    #[cfg(unix)]
    let terminate = async {
        match tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()) {
            Ok(mut signal) => {
                signal.recv().await;
            }
            Err(_) => std::future::pending::<()>().await,
        }
    };

    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();

    tokio::select! {
        _ = ctrl_c => {},
        _ = terminate => {},
    }
    log::info!("shutdown signal received");
}
