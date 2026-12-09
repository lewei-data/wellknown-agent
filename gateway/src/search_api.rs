//! `/s/<scope>/search` and `/snap/<id>` handlers.

use crate::models::SnapshotMeta;
use crate::search;
use crate::state::AppState;
use axum::extract::{Path, State};
use axum::http::{header, HeaderMap, StatusCode, Uri};
use axum::response::{IntoResponse, Response};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::Arc;
use std::time::Instant;

pub async fn search_handler(
    State(state): State<Arc<AppState>>,
    Path(token): Path<String>,
    headers: HeaderMap,
    uri: Uri,
) -> Response {
    if !state.cfg.search.enabled {
        return json_error(StatusCode::NOT_FOUND, "search is disabled");
    }
    let params = parse_query(uri.query().unwrap_or(""));
    let query = params.get("q").cloned().unwrap_or_default();
    let language = params
        .get("language")
        .cloned()
        .unwrap_or_else(|| "all".to_string());
    if let Err(message) = validate_search_input(&query, &language) {
        return json_error(StatusCode::BAD_REQUEST, message);
    }
    let session_id = headers
        .get("x-session-id")
        .or_else(|| headers.get("x-conversation-id"))
        .and_then(|v| v.to_str().ok())
        .filter(|value| !value.is_empty() && value.len() <= 128)
        .map(str::to_string);
    let request_id = headers
        .get("x-request-id")
        .and_then(|value| value.to_str().ok())
        .unwrap_or("-")
        .to_string();

    // 并发保护：饱和时最多等待 250ms，仍拿不到许可就快速失败。
    let permit = match tokio::time::timeout(
        std::time::Duration::from_millis(250),
        state.search_permits.clone().acquire_owned(),
    )
    .await
    {
        Ok(Ok(permit)) => permit,
        _ => {
            state.metrics.inc_search_rejected();
            log::warn!("search request_id={request_id} rejected: concurrency limit reached");
            return json_error(StatusCode::SERVICE_UNAVAILABLE, "gateway saturated, retry later");
        }
    };

    let state_for_task = state.clone();
    let task = tokio::task::spawn_blocking(move || {
        let _permit = permit;
        run_search(
            &state_for_task,
            &token,
            &query,
            &language,
            session_id,
            &request_id,
        )
    })
    .await;

    match task {
        Ok(Ok(value)) => json_response(value),
        Ok(Err((status, message))) => json_error(status, message),
        Err(err) => json_error(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("search task failed: {err}"),
        ),
    }
}

fn run_search(
    state: &AppState,
    token: &str,
    query: &str,
    language: &str,
    session_id: Option<String>,
    request_id: &str,
) -> Result<Value, (StatusCode, String)> {
    let scope = state
        .store
        .get_scope_by_token(token)
        .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e))?
        .ok_or_else(|| (StatusCode::NOT_FOUND, "invalid scope token".to_string()))?;

    let started = Instant::now();
    let queries = search::plan_queries(query, &scope, state.cfg.search.max_site_clauses);
    let mut raw = Vec::new();

    if !queries.is_empty() {
        if state.cfg.search.searxng_base_url.trim().is_empty() {
            return Err((
                StatusCode::SERVICE_UNAVAILABLE,
                "searxng_base_url is not configured".to_string(),
            ));
        }
        for planned in &queries {
            match search::searxng_search_with_retry(
                &state.agent,
                &state.cfg.search.searxng_base_url,
                planned,
                language,
            ) {
                Ok(mut results) => raw.append(&mut results),
                Err(err) => {
                    state.metrics.inc_search_errors();
                    log::warn!("searxng query failed: {err}");
                    if raw.is_empty() {
                        return Err((StatusCode::BAD_GATEWAY, err));
                    }
                }
            }
        }
    }

    let max_results = scope.max_results.max(1);
    let (kept, mut filtered) = search::dedupe_filter(raw, &scope, max_results);
    // 0 表示该范围不抓页面快照；未显式配置时 Scope 的默认值为 3。
    let depth = scope.snapshot_depth;
    let session = session_id.unwrap_or_default();
    let mut items = Vec::new();
    let mut pages = 0usize;

    let fetch_count = depth.min(kept.len()).min(8);
    let fetched = std::thread::scope(|threads| {
        let handles: Vec<_> = kept
            .iter()
            .take(fetch_count)
            .map(|result| {
                let agent = &state.page_agent;
                let max_bytes = state.snapshots.max_bytes();
                threads.spawn(move || search::fetch_page(agent, &result.url, max_bytes))
            })
            .collect();
        handles
            .into_iter()
            .map(|handle| {
                handle
                    .join()
                    .unwrap_or_else(|_| Err("page fetch panicked".to_string()))
            })
            .collect::<Vec<_>>()
    });

    for (index, result) in kept.iter().enumerate() {
        let mut item = json!({
            "title": result.title,
            "url": result.url,
            "content": result.content,
            "publishedDate": result.published_date,
        });

        if index < depth {
            let fetched_page = match fetched.get(index) {
                Some(Ok(page)) => Some(page),
                Some(Err(err)) => {
                    log::warn!("fetch page snapshot failed for {}: {err}", result.url);
                    None
                }
                None => None,
            };
            if let Some(page) = fetched_page {
                let allowed = search::host_from_url(&page.final_url)
                    .map(|host| search::host_allowed(&host, &scope))
                    .unwrap_or(false);
                if !allowed {
                    filtered += 1;
                    continue;
                }
                match state.snapshots.put_page(
                    &scope.id,
                    &session,
                    &result.url,
                    &page.final_url,
                    &result.title,
                    page.status as i64,
                    &page.content_type,
                    &page.text,
                ) {
                    Ok(meta) => {
                        item["snapshot_id"] = json!(meta.id);
                        item["final_url"] = json!(page.final_url);
                        pages += 1;
                        state.metrics.add_snapshot_bytes(meta.bytes.max(0) as u64);
                    }
                    Err(err) => log::warn!("write page snapshot failed: {err}"),
                }
            }
        }
        items.push(item);
    }

    let latency_ms = started.elapsed().as_millis() as u64;
    let diagnostics = json!({
        "mode": scope.mode,
        "queries": queries.len(),
        "filtered": filtered,
        "pages": pages,
        "latency_ms": latency_ms,
    });

    let search_snapshot = state
        .snapshots
        .put_search(&scope.id, &session, query, &items, &diagnostics)
        .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e))?;

    state.metrics.inc_search_queries();
    state.metrics.add_search_filtered(filtered as u64);
    state.metrics.add_search_latency(latency_ms);
    state.metrics.add_search_results(items.len() as u64);
    state.metrics.add_snapshot_pages(pages as u64);
    log::info!(
        "search request_id={request_id} scope={} mode={} results={} filtered={} pages={} latency_ms={latency_ms}",
        scope.id,
        scope.mode,
        items.len(),
        filtered,
        pages
    );

    Ok(json!({
        "query": query,
        "number_of_results": items.len(),
        "results": items,
        "snapshot_id": search_snapshot.id,
        "scope": scope.id,
        "diagnostics": diagnostics,
    }))
}

pub async fn snapshot_json(State(state): State<Arc<AppState>>, Path(id): Path<String>) -> Response {
    match state.snapshots.read(&id) {
        Ok(Some((meta, bytes))) => {
            let is_json = meta
                .mime
                .as_deref()
                .map(|mime| mime.contains("json"))
                .unwrap_or(false);
            let content = if is_json {
                serde_json::from_slice::<Value>(&bytes).unwrap_or(Value::Null)
            } else {
                Value::String(String::from_utf8_lossy(&bytes).to_string())
            };
            json_response(json!({ "meta": meta_json(&meta), "content": content }))
        }
        Ok(None) => json_error(StatusCode::NOT_FOUND, "snapshot not found"),
        Err(err) => json_error(StatusCode::INTERNAL_SERVER_ERROR, err),
    }
}

pub async fn snapshot_raw(State(state): State<Arc<AppState>>, Path(id): Path<String>) -> Response {
    match state.snapshots.read(&id) {
        Ok(Some((meta, bytes))) => (
            [(
                header::CONTENT_TYPE,
                meta.mime.unwrap_or_else(|| "application/octet-stream".to_string()),
            )],
            bytes,
        )
            .into_response(),
        Ok(None) => json_error(StatusCode::NOT_FOUND, "snapshot not found"),
        Err(err) => json_error(StatusCode::INTERNAL_SERVER_ERROR, err),
    }
}

fn meta_json(meta: &SnapshotMeta) -> Value {
    json!({
        "id": meta.id,
        "kind": meta.kind,
        "scope_id": meta.scope_id,
        "session_id": meta.session_id,
        "url": meta.url,
        "final_url": meta.final_url,
        "title": meta.title,
        "mime": meta.mime,
        "status": meta.status,
        "bytes": meta.bytes,
        "sha256": meta.sha256,
        "fetched_at": meta.fetched_at,
        "expires_at": meta.expires_at,
    })
}

fn parse_query(raw: &str) -> HashMap<String, String> {
    raw.split('&')
        .filter_map(|pair| {
            let (key, value) = pair.split_once('=')?;
            Some((decode_component(key), decode_component(value)))
        })
        .collect()
}

fn decode_component(value: &str) -> String {
    let value = value.replace('+', " ");
    percent_encoding::percent_decode_str(&value)
        .decode_utf8_lossy()
        .to_string()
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

const MAX_QUERY_CHARS: usize = 512;
const MAX_LANGUAGE_CHARS: usize = 16;

/// 限制搜索入参长度与字符集，避免超长查询打爆上游或日志。
fn validate_search_input(query: &str, language: &str) -> Result<(), String> {
    if query.trim().is_empty() {
        return Err("q is required".to_string());
    }
    if query.chars().count() > MAX_QUERY_CHARS {
        return Err(format!("q exceeds {MAX_QUERY_CHARS} characters"));
    }
    if language.is_empty()
        || language.chars().count() > MAX_LANGUAGE_CHARS
        || !language
            .chars()
            .all(|ch| ch.is_ascii_alphanumeric() || ch == '-' || ch == '_')
    {
        return Err("language is invalid".to_string());
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::validate_search_input;

    #[test]
    fn rejects_empty_query() {
        assert!(validate_search_input("   ", "all").is_err());
    }

    #[test]
    fn rejects_overlong_query() {
        assert!(validate_search_input(&"a".repeat(513), "all").is_err());
        assert!(validate_search_input(&"a".repeat(512), "all").is_ok());
    }

    #[test]
    fn validates_language() {
        assert!(validate_search_input("rust", "zh-CN").is_ok());
        assert!(validate_search_input("rust", "all").is_ok());
        assert!(validate_search_input("rust", "zh CN").is_err());
        assert!(validate_search_input("rust", "x".repeat(17).as_str()).is_err());
    }
}
