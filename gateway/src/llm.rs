//! `/g/<token>/v1/*` LLM reverse proxy.
//!
//! Phase 1 keeps the proxy deliberately thin: forward the request, add cache
//! routing headers, tee SSE lines to the client and archive one turn.

use crate::cache::{self, Usage};
use crate::config::ModelConfig;
use crate::metrics::Metrics;
use crate::state::AppState;
use crate::store::{Store, TurnRecord};
use axum::body::{Body, Bytes};
use axum::extract::{Path, State};
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Read};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio_stream::wrappers::ReceiverStream;

const MAX_ARCHIVED_REQUEST: usize = 256 * 1024;
const MAX_ARCHIVED_RESPONSE: usize = 64 * 1024;

pub async fn proxy(
    State(state): State<Arc<AppState>>,
    Path((token, rest)): Path<(String, String)>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    let request_id = headers
        .get("x-request-id")
        .and_then(|value| value.to_str().ok())
        .unwrap_or("-")
        .to_string();

    if !state.cfg.llm.path_tokens.is_empty()
        && !state.cfg.llm.path_tokens.iter().any(|t| t == &token)
    {
        return error_response(StatusCode::FORBIDDEN, "invalid gateway token");
    }

    if rest.trim_matches('/').is_empty() {
        return error_response(StatusCode::NOT_FOUND, "missing upstream path");
    }

    let mut payload: Value = match serde_json::from_slice(&body) {
        Ok(value) => value,
        Err(_) => return error_response(StatusCode::BAD_REQUEST, "request body is not JSON"),
    };

    let model_name = payload
        .get("model")
        .and_then(|v| v.as_str())
        .map(|v| v.to_string())
        .unwrap_or_else(|| state.cfg.llm.default_model.clone());

    let model = match resolve_model(
        &state.cfg.llm.models,
        &state.cfg.llm.default_model,
        &model_name,
    ) {
        Some(model) => model,
        None => {
            return error_response(
                StatusCode::BAD_REQUEST,
                format!("unknown model: {model_name}"),
            )
        }
    };

    if payload.get("model").is_none() {
        payload["model"] = json!(model_name);
    }

    // 并发保护：饱和时最多等待 250ms，仍拿不到许可就快速失败，避免阻塞线程池被拖垮。
    let permit = match tokio::time::timeout(
        Duration::from_millis(250),
        state.llm_permits.clone().acquire_owned(),
    )
    .await
    {
        Ok(Ok(permit)) => permit,
        _ => {
            state.metrics.inc_llm_rejected();
            log::warn!("llm request_id={request_id} rejected: concurrency limit reached");
            return error_response(
                StatusCode::SERVICE_UNAVAILABLE,
                "gateway saturated, retry later",
            );
        }
    };

    let session_id = cache::session_id(&headers, &payload)
        .unwrap_or_else(|| format!("gw-{}", uuid::Uuid::new_v4()));
    let prefix_fp = cache::prefix_fingerprint(&payload);
    let request_fp = request_fingerprint(&body);

    let mut outbound_headers = headers.clone();
    cache::apply_outbound(
        &mut outbound_headers,
        &mut payload,
        &session_id,
        &model.cache,
    );

    let upstream_body = match serde_json::to_vec(&payload) {
        Ok(bytes) => bytes,
        Err(err) => {
            return error_response(
                StatusCode::BAD_REQUEST,
                format!("cannot re-encode request: {err}"),
            )
        }
    };

    let url = join_upstream(&model.base_url, &rest);

    let use_env_auth = model.auth.eq_ignore_ascii_case("env");
    let mut forwarded = Vec::new();
    for (name, value) in outbound_headers.iter() {
        let name = name.as_str();
        if matches!(
            name,
            "host" | "content-length" | "content-type" | "connection" | "accept-encoding"
                | "transfer-encoding"
        ) {
            continue;
        }
        if use_env_auth && name == "authorization" {
            continue;
        }
        if let Ok(value) = value.to_str() {
            forwarded.push((name.to_string(), value.to_string()));
        }
    }
    forwarded.push(("content-type".to_string(), "application/json".to_string()));

    if use_env_auth {
        if let Some(env_name) = model.api_key_env.as_deref() {
            if let Ok(key) = std::env::var(env_name) {
                if !key.trim().is_empty() {
                    forwarded.push(("authorization".to_string(), format!("Bearer {key}")));
                }
            }
        }
    }

    let stream_requested = payload
        .get("stream")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let request_json = clip(String::from_utf8_lossy(&upstream_body).to_string(), MAX_ARCHIVED_REQUEST);
    let started = Instant::now();

    let agent = state.agent.clone();
    let send_result = tokio::task::spawn_blocking(move || {
        let mut request = agent.post(&url);
        for (name, value) in &forwarded {
            request = request.set(name, value);
        }
        match request.send_bytes(&upstream_body) {
            Ok(response) => Ok(response),
            Err(ureq::Error::Status(code, response)) => {
                let text = response
                    .into_string()
                    .unwrap_or_else(|_| "upstream error".to_string());
                Err((code, text))
            }
            Err(err) => Err((502u16, err.to_string())),
        }
    })
    .await;

    let response = match send_result {
        Ok(Ok(response)) => response,
        Ok(Err((code, text))) => {
            state.metrics.inc_requests();
            state.metrics.inc_upstream_errors();
            let latency = started.elapsed().as_millis() as u64;
            state.metrics.add_llm_latency(latency);
            log::warn!(
                "llm request_id={request_id} model={model_name} status={code} latency_ms={latency} upstream error"
            );
            record_turn(
                &state.store,
                &state.metrics,
                TurnRecord {
                    session_id,
                    model: model_name,
                    prefix_fp,
                    request_fp,
                    status: code,
                    usage_json: None,
                    cache_hit: 0,
                    cache_miss: 0,
                    latency_ms: latency,
                    aborted: false,
                    request_json: Some(request_json),
                    response_text: Some(clip(text.clone(), MAX_ARCHIVED_RESPONSE)),
                },
            );
            return error_response(status_from_u16(code), text);
        }
        Err(err) => {
            state.metrics.inc_requests();
            state.metrics.inc_upstream_errors();
            let latency = started.elapsed().as_millis() as u64;
            state.metrics.add_llm_latency(latency);
            log::warn!(
                "llm request_id={request_id} model={model_name} status=502 latency_ms={latency} task error: {err}"
            );
            return error_response(
                StatusCode::BAD_GATEWAY,
                format!("upstream task failed: {err}"),
            );
        }
    };

    state.metrics.inc_requests();
    let status = response.status();
    let content_type = response
        .header("content-type")
        .unwrap_or("application/json")
        .to_string();
    let is_sse = content_type.contains("text/event-stream");

    if stream_requested && is_sse {
        return stream_response(
            response,
            state.store.clone(),
            state.metrics.clone(),
            session_id,
            model_name,
            prefix_fp,
            request_fp,
            request_json,
            request_id.clone(),
            started,
            permit,
        );
    }

    let read_result = tokio::task::spawn_blocking(move || {
        let mut buffer = Vec::new();
        let mut reader = response.into_reader();
        let read_ok = reader.read_to_end(&mut buffer).is_ok();
        let usage = serde_json::from_slice::<Value>(&buffer)
            .ok()
            .and_then(|value| cache::extract_usage(&value));
        (buffer, usage, read_ok)
    })
    .await;

    let (buffer, usage, read_ok) = match read_result {
        Ok(result) => result,
        Err(err) => {
            state.metrics.inc_upstream_errors();
            return error_response(
                StatusCode::BAD_GATEWAY,
                format!("upstream read failed: {err}"),
            );
        }
    };

    let usage = usage.unwrap_or_default();
    state.metrics.add_usage(usage.hit, usage.miss);
    record_turn(
        &state.store,
        &state.metrics,
        TurnRecord {
            session_id,
            model: model_name.clone(),
            prefix_fp,
            request_fp,
            status,
            usage_json: Some(usage_json(usage)),
            cache_hit: usage.hit,
            cache_miss: usage.miss,
            latency_ms: started.elapsed().as_millis() as u64,
            aborted: !read_ok,
            request_json: Some(request_json),
            response_text: Some(clip(
                String::from_utf8_lossy(&buffer).to_string(),
                MAX_ARCHIVED_RESPONSE,
            )),
        },
    );

    let latency = started.elapsed().as_millis() as u64;
    state.metrics.add_llm_latency(latency);
    log::info!(
        "llm request_id={request_id} model={model_name} status={status} stream=false latency_ms={latency} aborted={}",
        !read_ok
    );

    Response::builder()
        .status(status_from_u16(status))
        .header(header::CONTENT_TYPE, content_type)
        .body(Body::from(buffer))
        .unwrap_or_else(|_| error_response(StatusCode::BAD_GATEWAY, "invalid response"))
}

#[allow(clippy::too_many_arguments)]
fn stream_response(
    response: ureq::Response,
    store: Store,
    metrics: Arc<Metrics>,
    session_id: String,
    model_name: String,
    prefix_fp: String,
    request_fp: String,
    request_json: String,
    request_id: String,
    started: Instant,
    _permit: tokio::sync::OwnedSemaphorePermit,
) -> Response {
    let status = response.status();
    let (tx, rx) = tokio::sync::mpsc::channel::<Result<Bytes, std::io::Error>>(64);

    tokio::task::spawn_blocking(move || {
        let mut reader = BufReader::new(response.into_reader());
        let mut line = String::new();
        let mut usage = Usage::default();
        let mut aborted = false;

        loop {
            line.clear();
            match reader.read_line(&mut line) {
                Ok(0) => break,
                Ok(_) => {
                    if let Some(parsed) = cache::usage_from_sse_line(&line) {
                        usage = parsed;
                    }
                    if tx.blocking_send(Ok(Bytes::from(line.clone()))).is_err() {
                        aborted = true;
                        break;
                    }
                }
                Err(_) => {
                    aborted = true;
                    break;
                }
            }
        }

        if aborted {
            metrics.inc_aborted_streams();
        }
        metrics.add_usage(usage.hit, usage.miss);
        let latency = started.elapsed().as_millis() as u64;
        metrics.add_llm_latency(latency);
        log::info!(
            "llm request_id={request_id} model={model_name} status={status} stream=true aborted={aborted} latency_ms={latency}"
        );
        record_turn(
            &store,
            &metrics,
            TurnRecord {
                session_id,
                model: model_name,
                prefix_fp,
                request_fp,
                status,
                usage_json: Some(usage_json(usage)),
                cache_hit: usage.hit,
                cache_miss: usage.miss,
                latency_ms: started.elapsed().as_millis() as u64,
                aborted,
                request_json: Some(request_json),
                response_text: None,
            },
        );
    });

    let body = Body::from_stream(ReceiverStream::new(rx));
    Response::builder()
        .status(status_from_u16(status))
        .header(header::CONTENT_TYPE, "text/event-stream; charset=utf-8")
        .header(header::CACHE_CONTROL, "no-cache")
        .header("x-accel-buffering", "no")
        .body(body)
        .unwrap_or_else(|_| error_response(StatusCode::BAD_GATEWAY, "invalid stream response"))
}

fn resolve_model(
    models: &std::collections::HashMap<String, ModelConfig>,
    default_name: &str,
    name: &str,
) -> Option<ModelConfig> {
    models
        .get(name)
        .cloned()
        .or_else(|| models.get(default_name).cloned())
        .or_else(|| {
            if models.len() == 1 {
                models.values().next().cloned()
            } else {
                None
            }
        })
}

/// Join an upstream base URL with the incoming path without duplicating the
/// version segment. WellKnown sends `/v1/chat/completions`; vendor base URLs
/// normally already end in `/v1`, so `.../v1` + `v1/chat/...` would otherwise
/// become `.../v1/v1/chat/...`.
fn join_upstream(base: &str, rest: &str) -> String {
    let base = base.trim_end_matches('/');
    let mut path = rest.trim_start_matches('/');

    if let Some(segment) = base.rsplit('/').next() {
        if !segment.is_empty() && !segment.contains('.') && !segment.contains(':') {
            if path == segment {
                path = "";
            } else if let Some(stripped) = path.strip_prefix(&format!("{segment}/")) {
                path = stripped;
            }
        }
    }

    if path.is_empty() {
        base.to_string()
    } else {
        format!("{base}/{path}")
    }
}

fn request_fingerprint(body: &[u8]) -> String {
    use sha2::{Digest, Sha256};
    let mut hasher = Sha256::new();
    hasher.update(body);
    hasher
        .finalize()
        .iter()
        .take(8)
        .map(|b| format!("{b:02x}"))
        .collect()
}

fn usage_json(usage: Usage) -> String {
    json!({
        "prompt_tokens": usage.prompt_tokens,
        "cache_hit_tokens": usage.hit,
        "cache_miss_tokens": usage.miss,
    })
    .to_string()
}

fn record_turn(store: &Store, metrics: &Metrics, turn: TurnRecord) {
    let prefix_fp = turn.prefix_fp.clone();
    let session_id = turn.session_id.clone();
    match store.record_turn(&turn) {
        Ok(outcome) => {
            if outcome.prefix_changed {
                metrics.inc_prefix_changes();
                log::warn!("session {session_id} prefix fingerprint changed: {prefix_fp}");
            }
        }
        Err(err) => log::error!("record turn for {session_id} failed: {err}"),
    }
}

fn status_from_u16(code: u16) -> StatusCode {
    StatusCode::from_u16(code).unwrap_or(StatusCode::BAD_GATEWAY)
}

fn clip(text: String, max: usize) -> String {
    if text.len() <= max {
        return text;
    }
    let mut end = max;
    while end > 0 && !text.is_char_boundary(end) {
        end -= 1;
    }
    format!("{}...[truncated]", &text[..end])
}

fn error_response(status: StatusCode, message: impl Into<String>) -> Response {
    (
        status,
        [(header::CONTENT_TYPE, "application/json; charset=utf-8")],
        json!({"error": message.into()}).to_string(),
    )
        .into_response()
}

#[cfg(test)]
mod tests {
    use super::join_upstream;

    #[test]
    fn does_not_duplicate_version_segment() {
        assert_eq!(
            join_upstream("https://api.deepseek.com/v1", "v1/chat/completions"),
            "https://api.deepseek.com/v1/chat/completions"
        );
        assert_eq!(
            join_upstream("https://api.openai.com", "v1/chat/completions"),
            "https://api.openai.com/v1/chat/completions"
        );
        assert_eq!(
            join_upstream("http://127.0.0.1:19001/v1/", "/v1/embeddings"),
            "http://127.0.0.1:19001/v1/embeddings"
        );
    }
}
