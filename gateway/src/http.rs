//! HTTP surface for Phase 1: health, metrics, LLM proxy and session archive.

use crate::llm;
use crate::search_api;
use crate::state::AppState;
use axum::extract::{DefaultBodyLimit, Path, State};
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::{any, delete, get};
use axum::Router;
use serde_json::{json, Value};
use std::sync::Arc;

pub fn router(state: Arc<AppState>) -> Router {
    let limit = DefaultBodyLimit::max(state.cfg.llm.max_body_mb.saturating_mul(1024 * 1024));
    Router::new()
        .route("/healthz", get(health))
        .route("/metrics", get(metrics))
        .route("/g/{token}/{*rest}", any(llm::proxy))
        .route("/s/{token}/search", get(search_api::search_handler))
        .route("/snap/{id}", get(search_api::snapshot_json))
        .route("/snap/{id}/raw", get(search_api::snapshot_raw))
        .route("/v1/sessions", get(list_sessions))
        .route("/v1/sessions/{id}/export", get(export_session))
        .route("/v1/sessions/{id}", delete(delete_session))
        .layer(limit)
        .with_state(state)
}

async fn health(State(state): State<Arc<AppState>>) -> Response {
    json_response(json!({
        "ok": true,
        "service": "agent-gateway",
        "version": env!("CARGO_PKG_VERSION"),
        "models": state.cfg.llm.models.keys().collect::<Vec<_>>(),
        "default_model": state.cfg.llm.default_model,
        "session_ttl_days": state.cfg.session.ttl_days,
    }))
}

async fn metrics(State(state): State<Arc<AppState>>, headers: HeaderMap) -> Response {
    if !admin_ok(&state, &headers) {
        return json_error(StatusCode::UNAUTHORIZED, "admin token required");
    }
    (
        [(header::CONTENT_TYPE, "text/plain; version=0.0.4; charset=utf-8")],
        state.metrics.render(),
    )
        .into_response()
}

async fn list_sessions(State(state): State<Arc<AppState>>, headers: HeaderMap) -> Response {
    if !admin_ok(&state, &headers) {
        return json_error(StatusCode::UNAUTHORIZED, "admin token required");
    }
    match state.store.list_sessions() {
        Ok(sessions) => json_response(json!({"sessions": sessions})),
        Err(err) => json_error(StatusCode::INTERNAL_SERVER_ERROR, err),
    }
}

async fn export_session(
    State(state): State<Arc<AppState>>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Response {
    if !admin_ok(&state, &headers) {
        return json_error(StatusCode::UNAUTHORIZED, "admin token required");
    }
    match state.store.export_session(&id) {
        Ok(Some(export)) => json_response(export),
        Ok(None) => json_error(StatusCode::NOT_FOUND, "session not found"),
        Err(err) => json_error(StatusCode::INTERNAL_SERVER_ERROR, err),
    }
}

async fn delete_session(
    State(state): State<Arc<AppState>>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Response {
    if !admin_ok(&state, &headers) {
        return json_error(StatusCode::UNAUTHORIZED, "admin token required");
    }
    match state.store.delete_session(&id) {
        Ok(true) => json_response(json!({"deleted": id})),
        Ok(false) => json_error(StatusCode::NOT_FOUND, "session not found"),
        Err(err) => json_error(StatusCode::INTERNAL_SERVER_ERROR, err),
    }
}

fn admin_ok(state: &AppState, headers: &HeaderMap) -> bool {
    let expected = state.cfg.admin_token.as_deref().unwrap_or("").trim();
    if expected.is_empty() {
        return true;
    }
    let provided = headers
        .get(header::AUTHORIZATION)
        .and_then(|value| value.to_str().ok())
        .unwrap_or("");
    let provided = provided
        .strip_prefix("Bearer ")
        .or_else(|| provided.strip_prefix("bearer "))
        .unwrap_or(provided)
        .trim();
    provided == expected
}

fn json_response(value: Value) -> Response {
    (
        [(header::CONTENT_TYPE, "application/json; charset=utf-8")],
        value.to_string(),
    )
        .into_response()
}

fn json_error(status: StatusCode, message: impl Into<String>) -> Response {
    (
        status,
        [(header::CONTENT_TYPE, "application/json; charset=utf-8")],
        json!({"error": message.into()}).to_string(),
    )
        .into_response()
}
