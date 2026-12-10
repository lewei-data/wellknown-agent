//! HTTP surface for Phase 1: health, metrics, LLM proxy and session archive.

use crate::llm;
use crate::search_api;
use crate::state::AppState;
use crate::tools_api;
use axum::extract::{DefaultBodyLimit, Path, Request, State};
use axum::http::{header, HeaderMap, HeaderValue, StatusCode};
use axum::middleware::{self, Next};
use axum::response::{IntoResponse, Response};
use axum::routing::{any, delete, get, post};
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
        .route("/v1/tools/search", post(tools_api::search))
        .route("/v1/tools/fetch", post(tools_api::fetch))
        .route("/v1/tools/verify", post(tools_api::verify))
        .route("/snap/{id}", get(search_api::snapshot_json))
        .route("/snap/{id}/raw", get(search_api::snapshot_raw))
        .route("/v1/sessions", get(list_sessions))
        .route("/v1/sessions/{id}/export", get(export_session))
        .route("/v1/sessions/{id}/warm", post(warm_session))
        .route("/v1/sessions/{id}", delete(delete_session))
        .layer(limit)
        .layer(middleware::from_fn(request_id_layer))
        .with_state(state)
}

/// 为每个请求生成或透传 `x-request-id`，并回写到响应头，便于跨服务排障。
async fn request_id_layer(mut request: Request, next: Next) -> Response {
    let request_id = request
        .headers()
        .get("x-request-id")
        .and_then(|value| value.to_str().ok())
        .map(sanitize_request_id)
        .filter(|value| !value.is_empty())
        .unwrap_or_else(|| format!("req_{}", &uuid::Uuid::new_v4().simple().to_string()[..12]));
    if let Ok(value) = HeaderValue::from_str(&request_id) {
        request.headers_mut().insert("x-request-id", value);
    }
    let mut response = next.run(request).await;
    if let Ok(value) = HeaderValue::from_str(&request_id) {
        response.headers_mut().insert("x-request-id", value);
    }
    response
}

fn sanitize_request_id(raw: &str) -> String {
    raw.chars()
        .filter(|ch| ch.is_ascii_alphanumeric() || matches!(ch, '-' | '_' | '.'))
        .take(64)
        .collect()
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

async fn warm_session(
    State(state): State<Arc<AppState>>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Response {
    if !admin_ok(&state, &headers) {
        return json_error(StatusCode::UNAUTHORIZED, "admin token required");
    }
    if !state.cfg.session.warm_enabled {
        return json_error(StatusCode::FORBIDDEN, "warm disabled");
    }
    let request = match state.store.first_turn_request(&id) {
        Ok(Some(request)) => request,
        Ok(None) => return json_error(StatusCode::NOT_FOUND, "session or first turn not found"),
        Err(err) => return json_error(StatusCode::INTERNAL_SERVER_ERROR, err),
    };
    let body: Value = match serde_json::from_str(&request) {
        Ok(body) => body,
        Err(err) => {
            return json_error(
                StatusCode::UNPROCESSABLE_ENTITY,
                format!("first turn request invalid: {err}"),
            )
        }
    };
    let model_name = body
        .get("model")
        .and_then(Value::as_str)
        .unwrap_or(state.cfg.llm.default_model.as_str())
        .to_string();
    let model = match state.cfg.llm.models.get(&model_name) {
        Some(model) => model.clone(),
        None => {
            return json_error(
                StatusCode::NOT_FOUND,
                format!("model {model_name} not configured"),
            )
        }
    };
    let messages = body.get("messages").cloned().unwrap_or(Value::Null);
    if messages
        .as_array()
        .map(|items| items.is_empty())
        .unwrap_or(true)
    {
        return json_error(StatusCode::CONFLICT, "first turn has no messages");
    }
    let payload = json!({
        "model": model_name,
        "messages": messages,
        "max_tokens": 1,
        "stream": false,
    });
    let url = format!("{}/chat/completions", model.base_url.trim_end_matches('/'));
    let auth_key = if model.auth == "env" {
        model
            .api_key_env
            .as_ref()
            .and_then(|key| std::env::var(key).ok())
    } else {
        None
    };
    let agent = state.agent.clone();
    let timeout = state.cfg.llm.timeout_seconds.max(1);
    let started = std::time::Instant::now();
    let result = tokio::task::spawn_blocking(move || {
        let mut request = agent
            .post(&url)
            .timeout(std::time::Duration::from_secs(timeout))
            .set("Content-Type", "application/json");
        if let Some(key) = auth_key.as_deref() {
            request = request.set("Authorization", &format!("Bearer {key}"));
        }
        request.send_string(&payload.to_string())
    })
    .await;
    match result {
        Ok(Ok(response)) => json_response(json!({
            "ok": true,
            "model": model_name,
            "status": response.status(),
            "latency_ms": started.elapsed().as_millis() as u64,
        })),
        Ok(Err(err)) => json_error(StatusCode::BAD_GATEWAY, format!("warm request failed: {err}")),
        Err(err) => json_error(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("warm task failed: {err}"),
        ),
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
