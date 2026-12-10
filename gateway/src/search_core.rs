//! 复用的检索流水线：查询规划 → SearXNG → 范围过滤 → 严格范围 sitemap 兜底
//! → 并行抓页与页面快照。`/s/<token>/search` 与 `/v1/tools/*` 共用。

use crate::models::Scope;
use crate::search::{self, FetchedPage};
use crate::state::AppState;
use axum::http::StatusCode;
use std::time::Instant;

pub struct SearchHit {
    pub title: String,
    pub url: String,
    /// 上游返回的摘要（SearXNG 的 content）。
    pub snippet: String,
    pub published_date: Option<String>,
    pub final_url: Option<String>,
    pub page: Option<FetchedPage>,
    pub snapshot_id: Option<String>,
}

pub struct SearchRun {
    pub scope: Scope,
    pub hits: Vec<SearchHit>,
    pub queries: usize,
    pub filtered: usize,
    pub pages: usize,
    pub sitemap_urls: usize,
    pub sitemap_injected: usize,
    pub latency_ms: u64,
}

pub struct SearchRequest<'a> {
    pub scope: Scope,
    /// 原始查询，sitemap 打分与品牌词判断使用。
    pub query: &'a str,
    /// 已规划的上游查询；为空时按 scope 自动规划。
    pub queries: Vec<String>,
    pub language: &'a str,
    pub request_domains: Vec<String>,
    pub session_id: Option<String>,
    pub max_results: usize,
    /// 需要抓取并生成快照的结果条数。
    pub fetch_count: usize,
    /// 抓页预算；None 使用默认 15 秒。
    pub fetch_timeout: Option<std::time::Duration>,
}

pub fn run(
    state: &AppState,
    req: SearchRequest<'_>,
) -> Result<SearchRun, (StatusCode, String)> {
    let mut scope = req.scope;
    let strict_scope = scope.mode.eq_ignore_ascii_case("strict");
    let request_domains = req.request_domains;
    // 严格范围：设置页下发的域名白名单直接覆盖 scopes.json。
    if strict_scope && !request_domains.is_empty() {
        scope.domains = request_domains.clone();
    }

    let started = Instant::now();
    let queries = if req.queries.is_empty() {
        search::plan_queries(req.query, &scope, state.cfg.search.max_site_clauses)
    } else {
        req.queries
    };
    let mut raw = Vec::new();
    let mut upstream_error: Option<String> = None;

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
                req.language,
            ) {
                Ok(mut results) => raw.append(&mut results),
                Err(err) => {
                    state.metrics.inc_search_errors();
                    log::warn!("searxng query failed: {err}");
                    if raw.is_empty() {
                        upstream_error = Some(err);
                    }
                }
            }
        }
    }

    let max_results = req.max_results.max(1);
    let upstream_error = if raw.is_empty() { upstream_error } else { None };
    let (mut kept, mut filtered) = search::dedupe_filter(raw, &scope, max_results);

    let depth = req.fetch_count;
    let fetch_timeout = req.fetch_timeout;
    let scan_domains = if strict_scope {
        scope.domains.clone()
    } else {
        request_domains.clone()
    };
    let mut sitemap_urls = 0usize;
    let mut sitemap_injected = 0usize;
    let mut prefetched: Vec<Result<FetchedPage, String>> = Vec::new();
    let should_scan_sitemap = !scan_domains.is_empty()
        && (strict_scope
            || kept.is_empty()
            || search::query_mentions_domains(req.query, &scan_domains));
    if should_scan_sitemap {
        let mut scan_scope = scope.clone();
        scan_scope.mode = "strict".to_string();
        scan_scope.domains = scan_domains;
        let (own, scanned, pages) = search::sitemap_fallback(
            &state.page_agent,
            &scan_scope,
            req.query,
            req.language,
            max_results,
            state.snapshots.max_bytes(),
        );
        sitemap_urls = scanned;
        if !own.is_empty() {
            sitemap_injected = own.len();
            if kept.is_empty() {
                kept = own;
                prefetched = pages.into_iter().map(Ok).collect();
            } else {
                kept = search::prepend_unique(own, kept, max_results);
                if depth == 0 {
                    prefetched = pages.into_iter().map(Ok).collect();
                }
            }
        }
    }
    if kept.is_empty() {
        if let Some(err) = upstream_error {
            return Err((StatusCode::BAD_GATEWAY, err));
        }
    }

    let session = req.session_id.unwrap_or_default();
    let snapshot_floor = if depth == 0 && sitemap_injected > 0 {
        sitemap_injected.min(3)
    } else {
        0
    };
    let fetch_count = depth.max(snapshot_floor).min(kept.len()).min(8);
    let fetched = if !prefetched.is_empty() {
        prefetched
    } else {
        // tinyproxy 对并发的新连接不稳定，按 2 条一批抓取，
        // 既能控制总延迟，又明显高于全并发的成功率。
        let mut pages = Vec::with_capacity(fetch_count);
        let targets: Vec<_> = kept.iter().take(fetch_count).collect();
        for chunk in targets.chunks(2) {
            let batch = std::thread::scope(|threads| {
                let handles: Vec<_> = chunk
                    .iter()
                    .map(|result| {
                        let agent = &state.page_agent;
                        let max_bytes = state.snapshots.max_bytes();
                        threads.spawn(move || match fetch_timeout {
                            Some(timeout) => search::fetch_page_with_budget(
                                agent,
                                &result.url,
                                max_bytes,
                                timeout,
                            ),
                            None => search::fetch_page(agent, &result.url, max_bytes),
                        })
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
            pages.extend(batch);
        }
        pages
    };

    let mut hits = Vec::new();
    let mut pages = 0usize;
    for (index, result) in kept.into_iter().enumerate() {
        let mut hit = SearchHit {
            title: result.title,
            url: result.url,
            snippet: result.content,
            published_date: result.published_date,
            final_url: None,
            page: None,
            snapshot_id: None,
        };
        if index < fetch_count {
            if let Some(Ok(page)) = fetched.get(index) {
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
                    &hit.url,
                    &page.final_url,
                    &hit.title,
                    page.status as i64,
                    &page.content_type,
                    &page.text,
                ) {
                    Ok(meta) => {
                        hit.snapshot_id = Some(meta.id);
                        hit.final_url = Some(page.final_url.clone());
                        pages += 1;
                        state.metrics.add_snapshot_bytes(meta.bytes.max(0) as u64);
                    }
                    Err(err) => log::warn!("write page snapshot failed: {err}"),
                }
                hit.page = Some(page.clone());
            } else if let Some(Err(err)) = fetched.get(index) {
                log::warn!("fetch page snapshot failed for {}: {err}", hit.url);
            }
        }
        hits.push(hit);
    }

    let latency_ms = started.elapsed().as_millis() as u64;
    state.metrics.inc_search_queries();
    state.metrics.add_search_filtered(filtered as u64);
    state.metrics.add_search_latency(latency_ms);
    state.metrics.add_search_results(hits.len() as u64);
    state.metrics.add_snapshot_pages(pages as u64);

    Ok(SearchRun {
        scope,
        hits,
        queries: queries.len(),
        filtered,
        pages,
        sitemap_urls,
        sitemap_injected,
        latency_ms,
    })
}
