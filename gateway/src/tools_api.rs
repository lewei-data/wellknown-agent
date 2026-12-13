//! DeepSeek 兼容的 `/v1/tools/search`、`/v1/tools/fetch` 与多源核查
//! `/v1/tools/verify`。鉴权使用 `Authorization: Bearer <scope_token>`。

use crate::config::ModelConfig;
use crate::models::Scope;
use crate::page;
use crate::rank;
use crate::search;
use crate::search_core::{self, SearchRequest};
use crate::state::AppState;
use axum::body::Bytes;
use axum::extract::State;
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use serde::Deserialize;
use serde_json::{json, Value};
use std::sync::Arc;
use std::time::Duration;

const MAX_QUERY_CHARS: usize = 128;
const MAX_CLAIM_CHARS: usize = 512;
const MAX_FETCH_URL_CHARS: usize = 8192;
const MAX_ENRICH_DEPTH: usize = 8;

#[derive(Deserialize)]
#[allow(dead_code)]
struct SearchBody {
    query: String,
    #[serde(default)]
    count: Option<usize>,
    #[serde(default)]
    ori_question: Option<String>,
    #[serde(default)]
    localization: Option<String>,
    #[serde(default)]
    need_content: Option<bool>,
    #[serde(default)]
    language: Option<String>,
    #[serde(default)]
    domains: Option<Vec<String>>,
}

#[derive(Deserialize)]
struct FetchBody {
    url: String,
}

#[derive(Deserialize)]
struct VerifyBody {
    #[serde(default)]
    claim: Option<String>,
    #[serde(default)]
    query: Option<String>,
    #[serde(default)]
    context: Option<String>,
    #[serde(default)]
    count: Option<usize>,
    #[serde(default)]
    language: Option<String>,
    #[serde(default)]
    domains: Option<Vec<String>>,
}

pub async fn search(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    if !state.cfg.search.enabled {
        return api_error(StatusCode::NOT_FOUND, "search is disabled");
    }
    let scope = match auth_scope(&state, &headers) {
        Ok(scope) => scope,
        Err(response) => return response,
    };
    let payload: SearchBody = match serde_json::from_slice(&body) {
        Ok(payload) => payload,
        Err(err) => return api_error(StatusCode::BAD_REQUEST, format!("invalid JSON: {err}")),
    };
    let query = payload.query.trim().to_string();
    let query_chars = query.chars().count();
    if query_chars == 0 || query_chars > MAX_QUERY_CHARS {
        return api_error(
            StatusCode::BAD_REQUEST,
            format!("'query' must be 1-{MAX_QUERY_CHARS} characters"),
        );
    }
    let max_count = state.cfg.tools.max_count.clamp(1, 50);
    let count = payload.count.unwrap_or(10);
    if !(1..=max_count).contains(&count) {
        return api_error(
            StatusCode::BAD_REQUEST,
            format!("'count' must be between 1 and {max_count}"),
        );
    }
    let language = payload.language.unwrap_or_else(|| "all".to_string());
    if !valid_language(&language) {
        return api_error(StatusCode::BAD_REQUEST, "'language' is invalid");
    }
    let domains = match payload.domains {
        Some(domains) => match search::validate_domains(&domains) {
            Ok(domains) => domains,
            Err(message) => return api_error(StatusCode::BAD_REQUEST, message),
        },
        None => Vec::new(),
    };
    let need_content = payload.need_content.unwrap_or(false);
    let session_id = session_id(&headers);
    let cache_key = format!(
        "search|{}|{}|{}|{}|{}|{}",
        scope.id,
        query,
        count,
        need_content as u8,
        language,
        domains.join(",")
    );
    if let Some(mut cached) = state.search_cache.get(&cache_key) {
        if let Some(diagnostics) = cached.get_mut("diagnostics") {
            diagnostics["cache_hit"] = json!(true);
        }
        return json_response(cached);
    }
    if !state.search_limiter.allow(&scope.id) {
        return api_error(StatusCode::TOO_MANY_REQUESTS, "search rate limit exceeded");
    }
    let permit = match acquire_permit(&state).await {
        Ok(permit) => permit,
        Err(response) => return response,
    };

    let state_for_task = state.clone();
    let task = tokio::task::spawn_blocking(move || {
        let _permit = permit;
        run_tool_search(
            &state_for_task,
            scope,
            query,
            count,
            need_content,
            language,
            domains,
            session_id,
        )
    })
    .await;
    match task {
        Ok(Ok(value)) => {
            state.search_cache.insert(
                cache_key,
                value.clone(),
                Duration::from_secs(state.cfg.tools.search_cache_ttl_seconds.max(1)),
            );
            json_response(value)
        }
        Ok(Err((status, message))) => api_error(status, message),
        Err(err) => api_error(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("search task failed: {err}"),
        ),
    }
}

#[allow(clippy::too_many_arguments)]
fn run_tool_search(
    state: &AppState,
    scope: Scope,
    query: String,
    count: usize,
    need_content: bool,
    language: String,
    domains: Vec<String>,
    session_id: Option<String>,
) -> Result<Value, (StatusCode, String)> {
    let queries = search::plan_queries(&query, &scope, state.cfg.search.max_site_clauses);
    let enrich_depth = state.cfg.tools.enrich_depth.clamp(1, MAX_ENRICH_DEPTH);
    let fetch_count = if need_content {
        count
    } else {
        count.min(enrich_depth)
    };
    let session_for_store = session_id.clone().unwrap_or_default();
    let run = search_core::run(
        state,
        SearchRequest {
            scope: scope.clone(),
            query: &query,
            queries,
            language: &language,
            request_domains: domains,
            session_id,
            max_results: count,
            fetch_count,
            fetch_timeout: Some(Duration::from_secs(
                state.cfg.tools.page_fetch_timeout_seconds.max(1),
            )),
        },
    )?;

    let terms = search::query_terms(&query);
    let now = rank::today_days();
    let mut ranked: Vec<(f64, Value)> = Vec::new();
    let total = run.hits.len().max(1);
    for (index, hit) in run.hits.iter().enumerate() {
        let base = hit.final_url.as_deref().unwrap_or(&hit.url);
        let host = search::host_from_url(base).unwrap_or_default();
        let meta = hit
            .page
            .as_ref()
            .and_then(|page| page.raw.as_deref())
            .map(|html| page::extract_meta(html, base));
        let markdown = hit
            .page
            .as_ref()
            .and_then(|page| page.raw.as_deref())
            .map(|html| page::html_to_markdown(&page::extract_main_html(html), base))
            .unwrap_or_default();
        let text = if markdown.trim().is_empty() {
            hit.page
                .as_ref()
                .map(|page| page.text.clone())
                .unwrap_or_default()
        } else {
            markdown.clone()
        };
        let title = if !hit.title.trim().is_empty() {
            hit.title.clone()
        } else {
            meta.as_ref()
                .map(|meta| meta.title.clone())
                .unwrap_or_default()
        };
        let date = meta
            .as_ref()
            .and_then(|meta| meta.published_at.as_deref())
            .or_else(|| hit.published_date.as_deref())
            .and_then(rank::normalize_date);
        let site_name = meta
            .as_ref()
            .and_then(|meta| meta.site_name.clone())
            .or_else(|| (!host.is_empty()).then(|| host.clone()));
        let site_icon = meta
            .as_ref()
            .and_then(|meta| meta.site_icon.clone())
            .or_else(|| (!host.is_empty()).then(|| format!("https://{host}/favicon.ico")));
        let authority = rank::authority_for(&host);
        let score = rank::rerank_score(
            &title,
            &text,
            &terms,
            index,
            total,
            authority,
            date.as_deref(),
            now,
        );
        let mut snippet = rank::snippet(&text, &terms);
        if snippet.chars().count() < 20 {
            snippet = hit.snippet.clone();
        }
        let mut summary = rank::summary(&text, &terms);
        if summary.chars().count() < 40 {
            summary = hit.snippet.clone();
        }
        if summary.is_empty() {
            summary = snippet.clone();
        }
        let item = json!({
            "rerank_score": score,
            "title": title,
            "url": hit.url,
            "snippet": snippet,
            "summary": summary,
            "content": if need_content {
                if markdown.trim().is_empty() { text } else { markdown }
            } else {
                String::new()
            },
            "site_name": site_name,
            "site_icon": site_icon,
            "date": date,
            "authority": authority,
        });
        ranked.push((score, item));
    }
    ranked.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
    let items: Vec<Value> = ranked
        .into_iter()
        .take(count)
        .map(|(_, item)| item)
        .collect();

    let diagnostics = json!({
        "mode": run.scope.mode,
        "domains": run.scope.domains.len(),
        "queries": run.queries,
        "filtered": run.filtered,
        "pages": run.pages,
        "sitemap_urls": run.sitemap_urls,
        "sitemap_injected": run.sitemap_injected,
        "enrich_depth": fetch_count.min(MAX_ENRICH_DEPTH),
        "latency_ms": run.latency_ms,
        "cache_hit": false,
    });

    let mut response = json!({
        "results": items,
        "diagnostics": diagnostics,
    });
    match state
        .snapshots
        .put_search(&run.scope.id, &session_for_store, &query, &items, &diagnostics)
    {
        Ok(meta) => response["snapshot_id"] = json!(meta.id),
        Err(err) => log::warn!("write tools search snapshot failed: {err}"),
    }
    log::info!(
        "tools search scope={} query_chars={} results={} need_content={} latency_ms={}",
        run.scope.id,
        query.chars().count(),
        items.len(),
        need_content,
        run.latency_ms
    );
    Ok(response)
}

pub async fn fetch(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    if !state.cfg.search.enabled {
        return api_error(StatusCode::NOT_FOUND, "fetch is disabled");
    }
    let scope = match auth_scope(&state, &headers) {
        Ok(scope) => scope,
        Err(response) => return response,
    };
    let payload: FetchBody = match serde_json::from_slice(&body) {
        Ok(payload) => payload,
        Err(err) => return api_error(StatusCode::BAD_REQUEST, format!("invalid JSON: {err}")),
    };
    let raw_url = payload.url.trim().to_string();
    if raw_url.is_empty() || raw_url.chars().count() > MAX_FETCH_URL_CHARS {
        return api_error(StatusCode::BAD_REQUEST, "'url' is required");
    }
    let parsed = match url::Url::parse(&raw_url) {
        Ok(parsed) => parsed,
        Err(_) => return api_error(StatusCode::BAD_REQUEST, "'url' is invalid"),
    };
    if parsed.username() != "" || parsed.password().is_some() {
        return api_error(StatusCode::BAD_REQUEST, "'url' must not contain credentials");
    }
    if !matches!(parsed.scheme(), "http" | "https") || parsed.host_str().is_none() {
        return api_error(
            StatusCode::BAD_REQUEST,
            "'url' must be an HTTP or HTTPS URL with a host",
        );
    }
    let host = parsed.host_str().unwrap_or("").to_ascii_lowercase();
    let cache_key = format!("fetch|{}", raw_url);
    if let Some(Ok(page)) = state.page_cache.get(&cache_key) {
        return json_response(fetch_response(&raw_url, page));
    }
    if !state.fetch_limiter.allow(&scope.id) {
        return api_error(StatusCode::TOO_MANY_REQUESTS, "fetch rate limit exceeded");
    }
    if !state.domain_limiter.allow(&host) {
        return api_error(
            StatusCode::TOO_MANY_REQUESTS,
            "target domain rate limit exceeded",
        );
    }
    let permit = match acquire_permit(&state).await {
        Ok(permit) => permit,
        Err(response) => return response,
    };

    let state_for_task = state.clone();
    let scope_for_task = scope.clone();
    let url_for_task = raw_url.clone();
    let task = tokio::task::spawn_blocking(move || {
        let _permit = permit;
        run_tool_fetch(&state_for_task, &scope_for_task, &url_for_task)
    })
    .await;
    match task {
        Ok(Ok((page, value))) => {
            state.page_cache.insert(
                cache_key,
                Ok(page),
                Duration::from_secs(state.cfg.tools.page_cache_ttl_seconds.max(1)),
            );
            json_response(value)
        }
        Ok(Err((status, message))) => api_error(status, message),
        Err(err) => api_error(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("fetch task failed: {err}"),
        ),
    }
}

fn run_tool_fetch(
    state: &AppState,
    scope: &Scope,
    url: &str,
) -> Result<(search::FetchedPage, Value), (StatusCode, String)> {
    let cached = state.page_cache.get(&format!("fetch|{url}"));
    let page = match cached {
        Some(Ok(page)) => page,
        Some(Err(err)) => return Err(fetch_error(&err)),
        None => match search::fetch_page(&state.page_agent, url, state.snapshots.max_bytes()) {
            Ok(page) => page,
            Err(err) => return Err(fetch_error(&err)),
        },
    };
    let base = page.final_url.clone();
    let meta = page
        .raw
        .as_deref()
        .map(|html| page::extract_meta(html, &base));
    let markdown = page
        .raw
        .as_deref()
        .map(|html| page::html_to_markdown(&page::extract_main_html(html), &base))
        .unwrap_or_default();
    let content = if markdown.trim().is_empty() {
        page.text.clone()
    } else {
        markdown
    };
    if content.trim().is_empty() {
        return Err((StatusCode::NOT_FOUND, "no extractable content".to_string()));
    }
    let title = if !page.title.trim().is_empty() {
        page.title.clone()
    } else {
        meta.as_ref()
            .map(|meta| meta.title.clone())
            .unwrap_or_default()
    };
    let snapshot = state
        .snapshots
        .put_page(
            &scope.id,
            "",
            url,
            &page.final_url,
            &title,
            page.status as i64,
            "text/markdown",
            &content,
        )
        .ok();
    let mut value = json!({
        "title": title,
        "content": content,
        "url": url,
        "final_url": page.final_url.clone(),
        "site_name": meta.as_ref().and_then(|meta| meta.site_name.clone()),
        "date": meta
            .as_ref()
            .and_then(|meta| meta.published_at.as_deref())
            .and_then(rank::normalize_date),
    });
    if let Some(snapshot) = snapshot {
        value["snapshot_id"] = json!(snapshot.id);
    }
    Ok((page, value))
}

fn fetch_response(url: &str, page: search::FetchedPage) -> Value {
    let base = page.final_url.clone();
    let meta = page
        .raw
        .as_deref()
        .map(|html| page::extract_meta(html, &base));
    let markdown = page
        .raw
        .as_deref()
        .map(|html| page::html_to_markdown(&page::extract_main_html(html), &base))
        .unwrap_or_default();
    let content = if markdown.trim().is_empty() {
        page.text.clone()
    } else {
        markdown
    };
    let title = if !page.title.trim().is_empty() {
        page.title.clone()
    } else {
        meta.as_ref()
            .map(|meta| meta.title.clone())
            .unwrap_or_default()
    };
    json!({
        "title": title,
        "content": content,
        "url": url,
        "final_url": page.final_url.clone(),
        "site_name": meta.as_ref().and_then(|meta| meta.site_name.clone()),
        "date": meta
            .as_ref()
            .and_then(|meta| meta.published_at.as_deref())
            .and_then(rank::normalize_date),
    })
}

pub async fn verify(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    if !state.cfg.search.enabled {
        return api_error(StatusCode::NOT_FOUND, "verify is disabled");
    }
    let scope = match auth_scope(&state, &headers) {
        Ok(scope) => scope,
        Err(response) => return response,
    };
    let payload: VerifyBody = match serde_json::from_slice(&body) {
        Ok(payload) => payload,
        Err(err) => return api_error(StatusCode::BAD_REQUEST, format!("invalid JSON: {err}")),
    };
    let claim = payload
        .claim
        .or(payload.query)
        .unwrap_or_default()
        .trim()
        .to_string();
    let claim_chars = claim.chars().count();
    if claim_chars == 0 || claim_chars > MAX_CLAIM_CHARS {
        return api_error(
            StatusCode::BAD_REQUEST,
            format!("'claim' must be 1-{MAX_CLAIM_CHARS} characters"),
        );
    }
    let max_count = state.cfg.tools.max_count.clamp(1, 50);
    let count = payload.count.unwrap_or(6).clamp(3, max_count.min(10));
    let language = payload.language.unwrap_or_else(|| "all".to_string());
    if !valid_language(&language) {
        return api_error(StatusCode::BAD_REQUEST, "'language' is invalid");
    }
    let domains = match payload.domains {
        Some(domains) => match search::validate_domains(&domains) {
            Ok(domains) => domains,
            Err(message) => return api_error(StatusCode::BAD_REQUEST, message),
        },
        None => Vec::new(),
    };
    let context = payload.context.unwrap_or_default();
    if !state.search_limiter.allow(&scope.id) {
        return api_error(StatusCode::TOO_MANY_REQUESTS, "verify rate limit exceeded");
    }
    let permit = match acquire_permit(&state).await {
        Ok(permit) => permit,
        Err(response) => return response,
    };

    let state_for_task = state.clone();
    let task = tokio::task::spawn_blocking(move || {
        let _permit = permit;
        run_verify(
            &state_for_task,
            scope,
            claim,
            context,
            count,
            language,
            domains,
        )
    })
    .await;
    match task {
        Ok(Ok(value)) => json_response(value),
        Ok(Err((status, message))) => api_error(status, message),
        Err(err) => api_error(
            StatusCode::INTERNAL_SERVER_ERROR,
            format!("verify task failed: {err}"),
        ),
    }
}

struct EvidenceItem {
    title: String,
    url: String,
    excerpt: String,
    score: f64,
    authority: i32,
    snapshot_id: Option<String>,
    stance: String,
    reason: String,
}

#[allow(clippy::too_many_arguments)]
fn run_verify(
    state: &AppState,
    scope: Scope,
    claim: String,
    context: String,
    count: usize,
    language: String,
    domains: Vec<String>,
) -> Result<Value, (StatusCode, String)> {
    let mut queries = Vec::new();
    let mut seen = std::collections::HashSet::new();
    let short_claim: String = claim.chars().take(MAX_QUERY_CHARS).collect();
    if seen.insert(short_claim.clone()) {
        queries.push(short_claim);
    }
    let terms = search::query_terms(&claim);
    if terms.len() > 1 {
        let keyword_query = terms
            .iter()
            .take(10)
            .cloned()
            .collect::<Vec<_>>()
            .join(" ");
        let keyword_query: String = keyword_query.chars().take(MAX_QUERY_CHARS).collect();
        if seen.insert(keyword_query.clone()) {
            queries.push(keyword_query);
        }
    }
    let planned: Vec<String> = queries
        .iter()
        .flat_map(|query| search::plan_queries(query, &scope, state.cfg.search.max_site_clauses))
        .collect();
    if planned.is_empty() {
        return Err((StatusCode::BAD_REQUEST, "claim has no searchable terms".into()));
    }

    let enrich_depth = state.cfg.tools.enrich_depth.clamp(1, MAX_ENRICH_DEPTH);
    let fetch_count = count.min(enrich_depth);
    let run = search_core::run(
        state,
        SearchRequest {
            scope: scope.clone(),
            query: &claim,
            queries: planned,
            language: &language,
            request_domains: domains,
            session_id: None,
            max_results: count,
            fetch_count,
            fetch_timeout: Some(Duration::from_secs(
                state.cfg.tools.page_fetch_timeout_seconds.max(1),
            )),
        },
    )?;

    let now = rank::today_days();
    let total = run.hits.len().max(1);
    let mut evidence: Vec<EvidenceItem> = Vec::new();
    for (index, hit) in run.hits.iter().enumerate() {
        if evidence.len() >= state.cfg.tools.verify.max_evidence.max(1) {
            break;
        }
        let base = hit.final_url.as_deref().unwrap_or(&hit.url);
        let host = search::host_from_url(base).unwrap_or_default();
        let text = hit
            .page
            .as_ref()
            .map(|page| {
                page.raw
                    .as_deref()
                    .map(|html| {
                        page::html_to_markdown(&page::extract_main_html(html), base)
                    })
                    .filter(|markdown| !markdown.trim().is_empty())
                    .unwrap_or_else(|| page.text.clone())
            })
            .unwrap_or_else(|| hit.snippet.clone());
        if text.trim().is_empty() {
            continue;
        }
        let sentences = rank::evidence_sentences(&text, &terms, 2);
        let excerpt = if sentences.is_empty() {
            rank::snippet(&text, &terms)
        } else {
            sentences.join(" ")
        };
        if excerpt.is_empty() {
            continue;
        }
        let meta = hit
            .page
            .as_ref()
            .and_then(|page| page.raw.as_deref())
            .map(|html| page::extract_meta(html, base));
        let title = if !hit.title.trim().is_empty() {
            hit.title.clone()
        } else {
            meta.as_ref()
                .map(|meta| meta.title.clone())
                .unwrap_or_default()
        };
        let date = meta
            .as_ref()
            .and_then(|meta| meta.published_at.as_deref())
            .or_else(|| hit.published_date.as_deref())
            .and_then(rank::normalize_date);
        let authority = rank::authority_for(&host);
        let score = rank::rerank_score(
            &title,
            &text,
            &terms,
            index,
            total,
            authority,
            date.as_deref(),
            now,
        );
        evidence.push(EvidenceItem {
            title,
            url: hit.url.clone(),
            excerpt,
            score,
            authority,
            snapshot_id: hit.snapshot_id.clone(),
            stance: "neutral".to_string(),
            reason: String::new(),
        });
    }

    if evidence.is_empty() {
        return Ok(json!({
            "claim": claim,
            "verdict": "insufficient",
            "confidence": 0.0,
            "summary": "没有检索到可用证据。",
            "evidence": [],
            "citations": [],
            "diagnostics": {
                "verifier": "none",
                "queries": run.queries,
                "filtered": run.filtered,
                "latency_ms": run.latency_ms,
            },
        }));
    }

    let mut verifier = "heuristic".to_string();
    let mut verdict = "insufficient".to_string();
    let mut confidence = 0.0f64;
    let mut summary = "未启用或调用判定模型失败，仅返回检索证据。".to_string();
    let judge_started = std::time::Instant::now();
    let judged = judge_verdict(state, &claim, &context, &mut evidence);
    let judge_latency_ms = judge_started.elapsed().as_millis() as u64;
    if let Some((judged_verdict, judged_confidence, rationale)) = judged {
        verifier = "llm".to_string();
        verdict = judged_verdict;
        confidence = judged_confidence;
        summary = rationale;
    }

    let mut evidence_json = Vec::new();
    for item in &evidence {
        evidence_json.push(json!({
            "stance": item.stance,
            "excerpt": item.excerpt,
            "reason": item.reason,
            "title": item.title,
            "url": item.url,
            "rerank_score": item.score,
            "authority": item.authority,
            "snapshot_id": item.snapshot_id,
        }));
    }
    let citations: Vec<Value> = evidence
        .iter()
        .map(|item| {
            json!({
                "url": item.url,
                "title": item.title,
                "cited_text": item.excerpt,
            })
        })
        .collect();

    let diagnostics = json!({
        "verifier": verifier,
        "model": verify_model_name(state),
        "mode": run.scope.mode,
        "queries": run.queries,
        "filtered": run.filtered,
        "pages": run.pages,
        "evidence": evidence.len(),
        "latency_ms": run.latency_ms + judge_latency_ms,
        "search_latency_ms": run.latency_ms,
        "judge_latency_ms": judge_latency_ms,
    });
    let mut response = json!({
        "claim": claim,
        "verdict": verdict,
        "confidence": confidence,
        "summary": summary,
        "evidence": evidence_json,
        "citations": citations,
        "diagnostics": diagnostics,
    });
    match state.snapshots.put_search(
        &run.scope.id,
        "",
        &claim,
        &evidence_json,
        &diagnostics,
    ) {
        Ok(meta) => response["snapshot_id"] = json!(meta.id),
        Err(err) => log::warn!("write verify snapshot failed: {err}"),
    }
    Ok(response)
}

fn verify_model_name(state: &AppState) -> String {
    let configured = state.cfg.tools.verify.llm_model.trim();
    if configured.is_empty() {
        state.cfg.llm.default_model.clone()
    } else {
        configured.to_string()
    }
}

fn judge_verdict(
    state: &AppState,
    claim: &str,
    context: &str,
    evidence: &mut [EvidenceItem],
) -> Option<(String, f64, String)> {
    if !state.cfg.tools.verify.llm_enabled {
        return None;
    }
    let model_name = verify_model_name(state);
    let model = state.cfg.llm.models.get(&model_name)?;
    let model = model.clone();
    let prompt = verify_prompt(claim, context, evidence);
    let body = json!({
        "model": model_name,
        "messages": [
            {"role": "system", "content": "你是严谨的事实核查员，只依据给定证据判断，不补充证据外的知识。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0,
        "max_tokens": 600,
        "stream": false,
    });
    let content = call_model(state, &model, &body)?;
    let parsed = parse_json_object(&content)?;
    let verdict = parsed
        .get("verdict")
        .and_then(Value::as_str)
        .unwrap_or("insufficient")
        .to_ascii_lowercase();
    let verdict = match verdict.as_str() {
        "supported" | "refuted" | "insufficient" | "conflicting" => verdict,
        _ => "insufficient".to_string(),
    };
    let confidence = parsed
        .get("confidence")
        .and_then(Value::as_f64)
        .unwrap_or(0.0)
        .clamp(0.0, 1.0);
    let rationale = parsed
        .get("summary")
        .or_else(|| parsed.get("rationale"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string();
    if let Some(stances) = parsed.get("stances").and_then(Value::as_array) {
        for stance in stances {
            let index = stance
                .get("index")
                .and_then(Value::as_u64)
                .map(|value| value as usize)
                .unwrap_or(0);
            if index == 0 || index > evidence.len() {
                continue;
            }
            let label = stance
                .get("stance")
                .and_then(Value::as_str)
                .unwrap_or("neutral")
                .to_ascii_lowercase();
            evidence[index - 1].stance = match label.as_str() {
                "support" | "refute" | "neutral" => label,
                _ => "neutral".to_string(),
            };
            evidence[index - 1].reason = stance
                .get("reason")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_string();
        }
    }
    Some((verdict, confidence, rationale))
}

fn verify_prompt(claim: &str, context: &str, evidence: &[EvidenceItem]) -> String {
    let mut prompt = String::new();
    prompt.push_str(
        "请判断下面的主张是否成立，只依据证据，不要使用证据之外的知识。\n\
         只输出 JSON，不要 Markdown 代码块，格式：\n\
         {\"verdict\":\"supported|refuted|insufficient|conflicting\",\"confidence\":0到1,\n\
         \"summary\":\"不超过200字的结论\",\"stances\":[{\"index\":1,\"stance\":\"support|refute|neutral\",\"reason\":\"不超过60字\"}]}\n\
         判定规则：supported 表示多数高权威证据直接支持；refuted 表示多数高权威证据直接反驳；\n\
         conflicting 表示高权威证据互相矛盾；insufficient 表示证据不足或无法判断。\n\n",
    );
    prompt.push_str("主张：");
    prompt.push_str(claim);
    prompt.push('\n');
    if !context.trim().is_empty() {
        prompt.push_str("补充背景：");
        prompt.push_str(context.trim());
        prompt.push('\n');
    }
    prompt.push_str("证据：\n");
    for (index, item) in evidence.iter().enumerate() {
        prompt.push_str(&format!(
            "[{}] 标题：{}｜来源：{}｜权威度：{}｜摘要：{}\n",
            index + 1,
            item.title,
            item.url,
            item.authority,
            item.excerpt
        ));
    }
    prompt
}

fn call_model(state: &AppState, model: &ModelConfig, body: &Value) -> Option<String> {
    let url = format!("{}/chat/completions", model.base_url.trim_end_matches('/'));
    let mut request = state
        .agent
        .post(&url)
        .timeout(Duration::from_secs(
            state.cfg.tools.verify.llm_timeout_seconds.max(5),
        ))
        .set("Content-Type", "application/json");
    if model.auth.eq_ignore_ascii_case("env") {
        if let Some(key) = model
            .api_key_env
            .as_ref()
            .and_then(|name| std::env::var(name).ok())
        {
            request = request.set("Authorization", &format!("Bearer {key}"));
        }
    }
    match request.send_string(&body.to_string()) {
        Ok(response) => match response.into_string() {
            Ok(text) => {
                let value: Value = serde_json::from_str(&text).ok()?;
                value
                    .get("choices")
                    .and_then(|choices| choices.get(0))
                    .and_then(|choice| choice.get("message"))
                    .and_then(|message| message.get("content"))
                    .and_then(Value::as_str)
                    .map(str::to_string)
            }
            Err(err) => {
                log::warn!("verify model read failed: {err}");
                None
            }
        },
        Err(err) => {
            log::warn!("verify model call failed: {err}");
            None
        }
    }
}

fn parse_json_object(text: &str) -> Option<Value> {
    let text = text.trim();
    let text = text
        .strip_prefix("```json")
        .or_else(|| text.strip_prefix("```"))
        .unwrap_or(text);
    let text = text.strip_suffix("```").unwrap_or(text).trim();
    let start = text.find('{')?;
    let end = text.rfind('}')?;
    if end <= start {
        return None;
    }
    serde_json::from_str(&text[start..=end]).ok()
}

async fn acquire_permit(
    state: &Arc<AppState>,
) -> Result<tokio::sync::OwnedSemaphorePermit, Response> {
    match tokio::time::timeout(
        Duration::from_millis(250),
        state.search_permits.clone().acquire_owned(),
    )
    .await
    {
        Ok(Ok(permit)) => Ok(permit),
        _ => {
            state.metrics.inc_search_rejected();
            Err(api_error(
                StatusCode::SERVICE_UNAVAILABLE,
                "gateway saturated, retry later",
            ))
        }
    }
}

fn auth_scope(state: &AppState, headers: &HeaderMap) -> Result<Scope, Response> {
    let provided = headers
        .get(header::AUTHORIZATION)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| {
            value
                .strip_prefix("Bearer ")
                .or_else(|| value.strip_prefix("bearer "))
        })
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .or_else(|| {
            headers
                .get("x-scope-token")
                .and_then(|value| value.to_str().ok())
                .map(str::trim)
                .filter(|value| !value.is_empty())
        });
    let Some(token) = provided else {
        return Err(api_error(StatusCode::UNAUTHORIZED, "missing API key"));
    };
    match state.store.get_scope_by_token(token) {
        Ok(Some(scope)) => Ok(scope),
        Ok(None) => Err(api_error(StatusCode::UNAUTHORIZED, "invalid API key")),
        Err(err) => {
            log::warn!("scope lookup failed: {err}");
            Err(api_error(
                StatusCode::INTERNAL_SERVER_ERROR,
                "scope lookup failed",
            ))
        }
    }
}

fn session_id(headers: &HeaderMap) -> Option<String> {
    headers
        .get("x-session-id")
        .or_else(|| headers.get("x-conversation-id"))
        .and_then(|value| value.to_str().ok())
        .filter(|value| !value.is_empty() && value.len() <= 128)
        .map(str::to_string)
}

fn valid_language(language: &str) -> bool {
    !language.is_empty()
        && language.chars().count() <= 16
        && language
            .chars()
            .all(|ch| ch.is_ascii_alphanumeric() || ch == '-' || ch == '_')
}

fn fetch_error(err: &str) -> (StatusCode, String) {
    if err.contains("private address") || err.contains("resolve") {
        return (StatusCode::FORBIDDEN, err.to_string());
    }
    if err.contains("transport") {
        return (StatusCode::BAD_GATEWAY, err.to_string());
    }
    (StatusCode::NOT_FOUND, err.to_string())
}

fn json_response(value: Value) -> Response {
    (
        [(header::CONTENT_TYPE, "application/json; charset=utf-8")],
        value.to_string(),
    )
        .into_response()
}

/// OpenAI 兼容错误结构，便于 WellKnown 与其他客户端直接透传。
fn api_error(status: StatusCode, message: impl Into<String>) -> Response {
    let kind = match status {
        StatusCode::BAD_REQUEST => "invalid_request_error",
        StatusCode::UNAUTHORIZED | StatusCode::FORBIDDEN => "authentication_error",
        StatusCode::TOO_MANY_REQUESTS => "rate_limit_error",
        StatusCode::NOT_FOUND => "not_found_error",
        _ => "server_error",
    };
    (
        status,
        [(header::CONTENT_TYPE, "application/json; charset=utf-8")],
        json!({
            "error": {
                "message": message.into(),
                "type": kind,
                "param": null,
                "code": kind,
            }
        })
        .to_string(),
    )
        .into_response()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_fenced_json() {
        let value = parse_json_object("```json\n{\"verdict\":\"supported\"}\n```").unwrap();
        assert_eq!(value["verdict"], "supported");
        let value = parse_json_object("前缀 {\"confidence\":0.8} 后缀").unwrap();
        assert_eq!(value["confidence"], 0.8);
        assert!(parse_json_object("not json").is_none());
    }

    #[test]
    fn validates_language_codes() {
        assert!(valid_language("zh-CN"));
        assert!(valid_language("all"));
        assert!(!valid_language("zh CN"));
        assert!(!valid_language(""));
    }
}
