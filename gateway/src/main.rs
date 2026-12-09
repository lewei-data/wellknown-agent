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
mod search;
mod search_api;
mod snapshot;
mod state;
mod store;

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
    });

    let app = http::router(state);
    spawn_session_gc(scheduler_store, cfg.session.ttl_days);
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

fn seed_scopes(cfg: &Config, store: &Store) -> Result<(), String> {    let path = std::path::Path::new(&cfg.search.scopes_file);
    if !path.exists() {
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
    for item in items {
        match serde_json::from_value::<Scope>(item.clone()) {
            Ok(scope) => match store.upsert_scope(&scope) {
                Ok(()) => count += 1,
                Err(err) => log::warn!("upsert scope {} failed: {err}", scope.id),
            },
            Err(err) => log::warn!("invalid scope entry: {err}"),
        }
    }
    log::info!("seeded {count} scopes from {}", path.display());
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
