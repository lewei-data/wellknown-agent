//! Scoped search: domain allowlists, query planning, SearXNG client and
//! post-filtering. Network calls are blocking; callers wrap them in
//! `spawn_blocking`.

use crate::models::{Scope, SearchResult};
use crate::snapshot::{decode_entities, html_to_text};
use percent_encoding::{utf8_percent_encode, NON_ALPHANUMERIC};
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::io::Read;
use std::net::{IpAddr, ToSocketAddrs};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

pub fn host_from_url(url: &str) -> Option<String> {
    let (_, rest) = url.split_once("://")?;
    let authority = rest.split(['/', '?', '#']).next()?;
    let host_port = authority.rsplit('@').next()?;
    if host_port.starts_with('[') {
        let end = host_port.find(']')?;
        let host = host_port[1..end].trim_end_matches('.').to_ascii_lowercase();
        return (!host.is_empty()).then_some(host);
    }
    let host = host_port
        .split(':')
        .next()?
        .trim_end_matches('.')
        .to_ascii_lowercase();
    (!host.is_empty()).then_some(host)
}

pub fn host_allowed(host: &str, scope: &Scope) -> bool {
    // open 范围不做域名过滤：plan_queries 原样透传查询，过滤阶段也必须放行，
    // 否则空 domains 会把所有结果全部丢弃。
    if scope.mode.eq_ignore_ascii_case("open") {
        return true;
    }
    let host = host.trim_end_matches('.').to_ascii_lowercase();
    for raw in &scope.domains {
        let domain = raw.trim().trim_end_matches('.').to_ascii_lowercase();
        if domain.is_empty() {
            continue;
        }
        let wildcard = domain.starts_with("*.");
        let base = domain.strip_prefix("*.").unwrap_or(&domain);
        if host_matches(
            &host,
            base,
            scope.allow_subdomains || wildcard,
            scope.www_equivalent,
        ) {
            return true;
        }
    }
    false
}

fn host_matches(host: &str, base: &str, subdomains: bool, www_equivalent: bool) -> bool {
    if host == base {
        return true;
    }
    if www_equivalent {
        let host = host.strip_prefix("www.").unwrap_or(host);
        let base = base.strip_prefix("www.").unwrap_or(base);
        if host == base {
            return true;
        }
        return subdomains && host.ends_with(&format!(".{base}"));
    }
    subdomains && host.ends_with(&format!(".{base}"))
}

/// Build one or more upstream queries. Strict scopes only ever query
/// allowlisted domains; if the allowlist is empty we send nothing.
pub fn plan_queries(query: &str, scope: &Scope, max_site_clauses: usize) -> Vec<String> {
    let query = query.trim();
    if query.is_empty() {
        return Vec::new();
    }
    if query.to_ascii_lowercase().contains("site:") {
        return vec![query.to_string()];
    }
    let mode = scope.mode.to_ascii_lowercase();
    if mode == "open" {
        return vec![query.to_string()];
    }
    if scope.domains.is_empty() {
        return if mode == "prefer" {
            vec![query.to_string()]
        } else {
            Vec::new()
        };
    }

    let chunk_size = max_site_clauses.max(1);
    let mut queries = Vec::new();
    if mode == "prefer" {
        queries.push(query.to_string());
    }
    // 归一化并去重：`*.boraydata.com` 与 `boraydata.com` 只保留一条 site 子句
    let mut seen = std::collections::HashSet::new();
    let domains: Vec<String> = scope
        .domains
        .iter()
        .map(|domain| {
            domain
                .trim()
                .trim_start_matches("*.")
                .trim()
                .to_ascii_lowercase()
        })
        .filter(|domain| !domain.is_empty() && seen.insert(domain.clone()))
        .collect();
    for chunk in domains.chunks(chunk_size) {
        let clause = chunk
            .iter()
            .map(|domain| format!("site:{domain}"))
            .collect::<Vec<_>>()
            .join(" OR ");
        queries.push(format!("{query} ({clause})"));
    }
    queries
}

pub fn searxng_search(
    agent: &ureq::Agent,
    base_url: &str,
    query: &str,
    language: &str,
) -> Result<Vec<SearchResult>, String> {
    let query = utf8_percent_encode(query, NON_ALPHANUMERIC).to_string();
    let language = utf8_percent_encode(language, NON_ALPHANUMERIC).to_string();
    let url = format!(
        "{}/search?q={query}&format=json&language={language}",
        base_url.trim_end_matches('/')
    );

    let response = agent
        .get(&url)
        .set("Accept", "application/json")
        .set("User-Agent", "agent-gateway/0.1")
        .call()
        .map_err(|err| match err {
            ureq::Error::Status(code, _) => format!("searxng returned status {code}"),
            ureq::Error::Transport(transport) => format!("searxng transport: {transport}"),
        })?;
    let body = response
        .into_string()
        .map_err(|e| format!("read searxng response: {e}"))?;
    let value: Value =
        serde_json::from_str(&body).map_err(|e| format!("decode searxng json: {e}"))?;
    parse_searxng_response(&value)
}

/// 引擎报错时重试一次（间隔 250ms）。合法的空结果不会触发重试。
pub fn searxng_search_with_retry(
    agent: &ureq::Agent,
    base_url: &str,
    query: &str,
    language: &str,
) -> Result<Vec<SearchResult>, String> {
    let first_err = match searxng_search(agent, base_url, query, language) {
        Ok(results) => return Ok(results),
        Err(err) => err,
    };
    std::thread::sleep(std::time::Duration::from_millis(250));
    match searxng_search(agent, base_url, query, language) {
        Ok(results) => Ok(results),
        Err(second) => Err(format!("{first_err}; retry: {second}")),
    }
}

/// 解析 SearXNG 响应。空结果且引擎报告错误时返回 Err，避免把上游故障伪装成“0 条成功”。
fn parse_searxng_response(value: &Value) -> Result<Vec<SearchResult>, String> {
    let mut results = Vec::new();
    if let Some(items) = value.get("results").and_then(|v| v.as_array()) {
        for item in items {
            let title = item
                .get("title")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let url = item
                .get("url")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            if url.is_empty() {
                continue;
            }
            let content = item
                .get("content")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let published_date = item
                .get("publishedDate")
                .and_then(|v| v.as_str())
                .map(str::to_string);
            results.push(SearchResult {
                title,
                url,
                content,
                published_date,
            });
        }
    }

    if results.is_empty() {
        let mut engine_errors = Vec::new();
        if let Some(items) = value.get("unresponsive_engines").and_then(|v| v.as_array()) {
            for item in items {
                let pair = match item.as_array() {
                    Some(pair) => pair,
                    None => continue,
                };
                let name = pair.first().and_then(|v| v.as_str()).unwrap_or("engine");
                let reason = pair.get(1).and_then(|v| v.as_str()).unwrap_or("error");
                engine_errors.push(format!("{name}: {reason}"));
            }
        }
        if !engine_errors.is_empty() {
            return Err(format!(
                "searxng engines unavailable: {}",
                engine_errors.join(", ")
            ));
        }
    }
    Ok(results)
}

pub fn dedupe_filter(
    results: Vec<SearchResult>,
    scope: &Scope,
    max_results: usize,
) -> (Vec<SearchResult>, usize) {
    let mut seen = std::collections::HashSet::new();
    let mut kept = Vec::new();
    let mut filtered = 0usize;
    for result in results {
        let Some(host) = host_from_url(&result.url) else {
            filtered += 1;
            continue;
        };
        if !host_allowed(&host, scope) {
            filtered += 1;
            continue;
        }
        let key = canonical_key(&result.url);
        if !seen.insert(key) {
            continue;
        }
        kept.push(result);
        if kept.len() >= max_results {
            break;
        }
    }
    (kept, filtered)
}

fn canonical_key(url: &str) -> String {
    let mut url = url.trim().to_string();
    if let Some(pos) = url.find('#') {
        url.truncate(pos);
    }
    url.trim_end_matches('/').to_ascii_lowercase()
}

#[derive(Clone)]
pub struct FetchedPage {
    pub final_url: String,
    pub status: u16,
    pub content_type: String,
    pub title: String,
    pub text: String,
    /// 原始 HTML，供 Markdown 转换与元数据抽取；非 HTML 页面为 None。
    pub raw: Option<String>,
}

pub fn fetch_page(
    agent: &ureq::Agent,
    url: &str,
    max_bytes: usize,
) -> Result<FetchedPage, String> {
    fetch_page_with_timeout(agent, url, max_bytes, Some(PAGE_FETCH_TIMEOUT))
}

/// 页面抓取统一上限，避免单个慢页面把搜索/快照请求拖到分钟级。
const PAGE_FETCH_TIMEOUT: Duration = Duration::from_secs(15);
/// sitemap 与打分阶段的页面抓取更短，保证搜索请求不被慢站点拖住。
const SITEMAP_DOC_TIMEOUT: Duration = Duration::from_secs(8);
const SITEMAP_PAGE_TIMEOUT: Duration = Duration::from_secs(5);

/// 供调用方指定抓页预算的入口，搜索结果增强使用更短的超时。
pub(crate) fn fetch_page_with_budget(
    agent: &ureq::Agent,
    url: &str,
    max_bytes: usize,
    timeout: Duration,
) -> Result<FetchedPage, String> {
    fetch_page_with_timeout(agent, url, max_bytes, Some(timeout))
}

fn fetch_page_with_timeout(
    agent: &ureq::Agent,
    url: &str,
    max_bytes: usize,
    timeout: Option<Duration>,
) -> Result<FetchedPage, String> {
    let host = host_from_url(url).ok_or_else(|| "invalid page url".to_string())?;
    ensure_public_host(&host)?;

    let mut request = agent.get(url).set(
        "User-Agent",
        "Mozilla/5.0 (compatible; agent-gateway/0.1; +https://ai.boraydata.com/agent)",
    );
    if let Some(timeout) = timeout {
        request = request.timeout(timeout);
    }
    let response = request.call().map_err(|err| match err {
        ureq::Error::Status(code, _) => format!("fetch status {code}"),
        ureq::Error::Transport(transport) => format!("fetch transport: {transport}"),
    })?;

    let final_url = response.get_url().to_string();
    let final_host =
        host_from_url(&final_url).ok_or_else(|| "invalid redirect target".to_string())?;
    ensure_public_host(&final_host)?;

    let status = response.status();
    let content_type = response
        .header("content-type")
        .unwrap_or("application/octet-stream")
        .to_string();

    let mut buffer = Vec::new();
    response
        .into_reader()
        .take(max_bytes as u64 + 1)
        .read_to_end(&mut buffer)
        .map_err(|e| format!("read page: {e}"))?;
    if buffer.len() > max_bytes {
        return Err("page exceeds snapshot size limit".to_string());
    }

    let raw = String::from_utf8_lossy(&buffer).to_string();
    let is_html = content_type.contains("html");
    let title = if is_html { extract_title(&raw) } else { String::new() };
    let text = if is_html { html_to_text(&raw) } else { raw.clone() };
    let raw = is_html.then_some(raw);

    Ok(FetchedPage {
        final_url,
        status,
        content_type,
        title,
        text,
        raw,
    })
}

fn extract_title(html: &str) -> String {
    let lower = html.to_ascii_lowercase();
    let Some(start) = lower.find("<title") else {
        return String::new();
    };
    let Some(tag_end) = lower[start..].find('>') else {
        return String::new();
    };
    let content_start = start + tag_end + 1;
    let Some(end) = lower[content_start..].find("</title>") else {
        return String::new();
    };
    decode_entities(html[content_start..content_start + end].trim())
}

const SITEMAP_MAX_BYTES: usize = 2_000_000;
const SITEMAP_MAX_FILES: usize = 5;
const SITEMAP_MAX_URLS: usize = 200;
const SITEMAP_MAX_PAGES: usize = 5;

/// strict 范围在 SearXNG 无结果时，直接读取域名 sitemap 并按关键词匹配页面。
/// 只依赖站点自身的 sitemap，不要求上游搜索引擎收录。
pub fn sitemap_fallback(
    agent: &ureq::Agent,
    scope: &Scope,
    query: &str,
    language: &str,
    max_results: usize,
    max_bytes: usize,
) -> (Vec<SearchResult>, usize, Vec<FetchedPage>) {
    let terms = query_terms(query);
    if terms.is_empty() {
        return (Vec::new(), 0, Vec::new());
    }
    // 不同域名的 sitemap 并行抓取，避免一个不可达域名把整体拖慢。
    let domains = sitemap_domains(scope);
    let sitemaps = std::thread::scope(|threads| {
        let handles: Vec<_> = domains
            .iter()
            .map(|domain| {
                let domain = domain.clone();
                threads.spawn(move || {
                    let result = cached_sitemap(agent, &domain);
                    (domain, result)
                })
            })
            .collect();
        handles
            .into_iter()
            .map(|handle| {
                handle.join().unwrap_or_else(|_| {
                    (
                        String::new(),
                        Err("sitemap fetch panicked".to_string()),
                    )
                })
            })
            .collect::<Vec<_>>()
    });
    let mut urls = Vec::new();
    let mut seen = HashSet::new();
    for (domain, result) in sitemaps {
        match result {
            Ok(list) => {
                for url in list {
                    if !url.starts_with("http") {
                        continue;
                    }
                    let Some(host) = host_from_url(&url) else {
                        continue;
                    };
                    if !host_allowed(&host, scope) {
                        continue;
                    }
                    if seen.insert(canonical_key(&url)) {
                        urls.push(url);
                    }
                }
            }
            Err(err) => log::warn!("sitemap unavailable for {domain}: {err}"),
        }
        if urls.len() >= SITEMAP_MAX_URLS {
            break;
        }
    }
    urls.truncate(SITEMAP_MAX_URLS);
    let total = urls.len();
    if total == 0 {
        return (Vec::new(), 0, Vec::new());
    }

    let lang_prefix = language_prefix(language);
    urls.sort_by_key(|url| {
        let lower = url.to_ascii_lowercase();
        let url_term = terms.iter().any(|term| lower.contains(term.as_str()));
        let lang_hit = lang_prefix
            .as_deref()
            .map(|prefix| lower.contains(prefix))
            .unwrap_or(false);
        (!url_term, !lang_hit)
    });

    let take = total.min(SITEMAP_MAX_PAGES);
    let mut pages: Vec<Result<FetchedPage, String>> = Vec::with_capacity(take);
    for chunk in urls.iter().take(take).collect::<Vec<_>>().chunks(2) {
        let batch = std::thread::scope(|threads| {
            let handles: Vec<_> = chunk
                .iter()
                .map(|url| {
                    threads.spawn(move || {
                        fetch_page_with_timeout(
                            agent,
                            url.as_str(),
                            max_bytes.max(256 * 1024),
                            Some(SITEMAP_PAGE_TIMEOUT),
                        )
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

    let mut scored: Vec<(usize, SearchResult, FetchedPage)> = Vec::new();
    for (url, page) in urls.iter().take(take).zip(pages.into_iter()) {
        let page = match page {
            Ok(page) => page,
            Err(err) => {
                log::warn!("sitemap page fetch failed for {url}: {err}");
                continue;
            }
        };
        let title_lower = page.title.to_lowercase();
        let text_lower = page.text.to_lowercase();
        let mut score = 0usize;
        for term in &terms {
            if title_lower.contains(term) {
                score += 3;
            }
            if text_lower.contains(term) {
                score += 1;
            }
        }
        if score == 0 {
            log::debug!(
                "sitemap no match url={url} status={} title_chars={} text_chars={}",
                page.status,
                page.title.chars().count(),
                page.text.chars().count()
            );
            continue;
        }
        log::debug!(
            "sitemap match url={url} status={} title_chars={} text_chars={} score={score}",
            page.status,
            page.title.chars().count(),
            page.text.chars().count()
        );
        let title = if page.title.trim().is_empty() {
            url_title(url)
        } else {
            page.title.trim().to_string()
        };
        scored.push((
            score,
            SearchResult {
                title,
                url: url.clone(),
                content: excerpt(&page.text, &terms),
                published_date: None,
            },
            page,
        ));
    }
    scored.sort_by(|a, b| b.0.cmp(&a.0));
    let mut results = Vec::new();
    let mut pages = Vec::new();
    for (_, result, page) in scored.into_iter().take(max_results) {
        results.push(result);
        pages.push(page);
    }
    (results, total, pages)
}

/// 解析 `/search?domains=a.com,*.b.com` 的白名单覆盖参数。
/// 设置页保存的域名白名单由 WellKnown 随请求下发，无需改 scopes.json 或重启网关。
pub fn parse_domains_param(raw: &str) -> Result<Vec<String>, String> {
    let parts: Vec<String> = raw
        .split(',')
        .map(str::trim)
        .filter(|part| !part.is_empty())
        .map(str::to_string)
        .collect();
    validate_domains(&parts)
}

/// 校验请求体里的域名白名单，统一小写并去重。
pub fn validate_domains(parts: &[String]) -> Result<Vec<String>, String> {
    let mut domains = Vec::new();
    let mut seen = HashSet::new();
    for part in parts {
        let domain = part.trim().to_ascii_lowercase();
        if domain.is_empty() {
            continue;
        }
        if !is_valid_domain(&domain) {
            return Err(format!("invalid domain: {part}"));
        }
        if seen.insert(domain.clone()) {
            domains.push(domain);
        }
    }
    if domains.len() > 50 {
        return Err("too many domains (max 50)".to_string());
    }
    Ok(domains)
}

fn is_valid_domain(domain: &str) -> bool {
    let host = domain.strip_prefix("*.").unwrap_or(domain);
    if host.is_empty() || host.len() > 253 || !host.contains('.') {
        return false;
    }
    if host.starts_with('.') || host.ends_with('.') || host.contains("..") {
        return false;
    }
    host.split('.').all(|label| {
        !label.is_empty()
            && label.len() <= 63
            && !label.starts_with('-')
            && !label.ends_with('-')
            && label
                .chars()
                .all(|ch| ch.is_ascii_alphanumeric() || ch == '-')
    })
}

/// 查询是否直接提到白名单域名或其品牌词（首个标签）。
pub fn query_mentions_domains(query: &str, domains: &[String]) -> bool {
    let query = query.to_lowercase();
    domains.iter().any(|domain| {
        let host = domain.trim().trim_start_matches("*.").to_lowercase();
        if host.is_empty() {
            return false;
        }
        if query.contains(&host) {
            return true;
        }
        host.split('.')
            .next()
            .map(|label| label.len() >= 4 && query.contains(label))
            .unwrap_or(false)
    })
}

/// 自有站点结果优先，按 URL 去重后截断。
pub fn prepend_unique(
    primary: Vec<SearchResult>,
    secondary: Vec<SearchResult>,
    limit: usize,
) -> Vec<SearchResult> {
    let mut seen = HashSet::new();
    primary
        .into_iter()
        .chain(secondary.into_iter())
        .filter(|result| seen.insert(canonical_key(&result.url)))
        .take(limit)
        .collect()
}

fn sitemap_domains(scope: &Scope) -> Vec<String> {
    let mut seen = HashSet::new();
    scope
        .domains
        .iter()
        .map(|domain| {
            domain
                .trim()
                .trim_start_matches("*.")
                .trim()
                .to_ascii_lowercase()
        })
        .filter(|domain| !domain.is_empty() && seen.insert(domain.clone()))
        .collect()
}

fn extract_loc_urls(xml: &str) -> Vec<String> {
    let mut urls = Vec::new();
    let mut rest = xml;
    while let Some(start) = rest.find("<loc>") {
        rest = &rest[start + 5..];
        let Some(end) = rest.find("</loc>") else {
            break;
        };
        let url = decode_entities(rest[..end].trim());
        if !url.is_empty() {
            urls.push(url);
        }
        rest = &rest[end + 6..];
    }
    urls
}

struct SitemapCacheEntry {
    expires: Instant,
    result: Result<Vec<String>, String>,
}

/// 进程内缓存 sitemap 列表：成功缓存 10 分钟，失败缓存 1 分钟，
/// 避免同一零结果查询反复等待不可达域名。
fn cached_sitemap(agent: &ureq::Agent, domain: &str) -> Result<Vec<String>, String> {
    static CACHE: OnceLock<Mutex<HashMap<String, SitemapCacheEntry>>> = OnceLock::new();
    let cache = CACHE.get_or_init(|| Mutex::new(HashMap::new()));
    if let Ok(guard) = cache.lock() {
        if let Some(entry) = guard.get(domain) {
            if entry.expires > Instant::now() {
                return entry.result.clone();
            }
        }
    }
    let result = sitemap_page_urls(agent, domain);
    let ttl = if result.is_ok() {
        Duration::from_secs(600)
    } else {
        Duration::from_secs(60)
    };
    if let Ok(mut guard) = cache.lock() {
        guard.insert(
            domain.to_string(),
            SitemapCacheEntry {
                expires: Instant::now() + ttl,
                result: result.clone(),
            },
        );
    }
    result
}

fn sitemap_page_urls(agent: &ureq::Agent, domain: &str) -> Result<Vec<String>, String> {
    let mut candidates = vec![format!("https://{domain}/sitemap.xml")];
    if !domain.starts_with("www.") {
        candidates.push(format!("https://www.{domain}/sitemap.xml"));
    }
    let mut last_err = String::new();
    // 顺序探测裸域名 / www：tinyproxy 对并发的新连接不稳定，顺序请求成功率更高。
    for url in candidates {
        let page = match fetch_page_with_timeout(
            agent,
            &url,
            SITEMAP_MAX_BYTES,
            Some(SITEMAP_DOC_TIMEOUT),
        ) {
            Ok(page) => page,
            Err(err) => {
                last_err = err;
                continue;
            }
        };
        let locs = extract_loc_urls(&page.text);
        if locs.is_empty() {
            last_err = format!("empty sitemap: {url}");
            continue;
        }
        let children: Vec<String> = locs
            .iter()
            .filter(|loc| loc.to_ascii_lowercase().ends_with(".xml"))
            .cloned()
            .collect();
        if children.is_empty() {
            return Ok(locs);
        }
        // sitemap index：展开一层子 sitemap，避免无限递归。
        let mut urls = Vec::new();
        for child in children.into_iter().take(SITEMAP_MAX_FILES) {
            match fetch_page_with_timeout(
                agent,
                &child,
                SITEMAP_MAX_BYTES,
                Some(SITEMAP_DOC_TIMEOUT),
            ) {
                Ok(child_page) => urls.extend(extract_loc_urls(&child_page.text)),
                Err(err) => log::warn!("fetch child sitemap failed: {child}: {err}"),
            }
        }
        if !urls.is_empty() {
            return Ok(urls);
        }
        last_err = format!("empty child sitemaps: {url}");
    }
    Err(last_err)
}

pub(crate) fn query_terms(query: &str) -> Vec<String> {
    let mut terms = Vec::new();
    let mut word = String::new();
    let mut cjk_run: Vec<char> = Vec::new();
    for ch in query.to_lowercase().chars() {
        if is_cjk(ch) {
            flush_word(&mut word, &mut terms);
            cjk_run.push(ch);
        } else if ch.is_alphanumeric() {
            flush_cjk(&mut cjk_run, &mut terms);
            word.push(ch);
        } else {
            flush_word(&mut word, &mut terms);
            flush_cjk(&mut cjk_run, &mut terms);
        }
    }
    flush_word(&mut word, &mut terms);
    flush_cjk(&mut cjk_run, &mut terms);
    if terms.is_empty() {
        let fallback = query.trim().to_lowercase();
        if !fallback.is_empty() {
            terms.push(fallback);
        }
    }
    terms.truncate(16);
    terms
}

fn is_cjk(ch: char) -> bool {
    matches!(
        ch as u32,
        0x3040..=0x30FF | 0x3400..=0x4DBF | 0x4E00..=0x9FFF | 0xAC00..=0xD7AF | 0xF900..=0xFAFF
    )
}

fn flush_word(word: &mut String, terms: &mut Vec<String>) {
    if word.chars().count() >= 2 {
        add_term(terms, word);
    }
    word.clear();
}

fn flush_cjk(run: &mut Vec<char>, terms: &mut Vec<String>) {
    if run.len() >= 2 {
        for pair in run.windows(2) {
            let term: String = pair.iter().collect();
            add_term(terms, &term);
        }
        if run.len() <= 4 {
            let whole: String = run.iter().collect();
            add_term(terms, &whole);
        }
    } else if let Some(ch) = run.first() {
        add_term(terms, &ch.to_string());
    }
    run.clear();
}

fn add_term(terms: &mut Vec<String>, value: &str) {
    if !value.is_empty() && !terms.iter().any(|term| term == value) {
        terms.push(value.to_string());
    }
}

fn language_prefix(language: &str) -> Option<String> {
    let code = language.split(['-', '_']).next()?.to_ascii_lowercase();
    match code.as_str() {
        "zh" | "ja" | "ko" | "fr" | "de" | "es" | "pt" | "ru" | "ar" => Some(format!("/{code}/")),
        _ => None,
    }
}

fn excerpt(text: &str, terms: &[String]) -> String {
    const MAX_CHARS: usize = 220;
    let lower = text.to_lowercase();
    if lower.len() == text.len() {
        let mut best: Option<(usize, usize)> = None;
        for term in terms {
            if let Some(pos) = lower.find(term) {
                if best.map(|(current, _)| pos < current).unwrap_or(true) {
                    best = Some((pos, term.len()));
                }
            }
        }
        if let Some((pos, term_len)) = best {
            let start = floor_char_boundary(text, pos.saturating_sub(60));
            let end = ceil_char_boundary(text, (pos + term_len + 140).min(text.len()));
            return truncate_chars(text[start..end].trim(), MAX_CHARS);
        }
    }
    truncate_chars(text.trim(), MAX_CHARS)
}

fn truncate_chars(text: &str, max: usize) -> String {
    let mut out: String = text.chars().take(max).collect();
    if text.chars().count() > max {
        out.push('…');
    }
    out
}

fn floor_char_boundary(text: &str, mut index: usize) -> usize {
    while index > 0 && !text.is_char_boundary(index) {
        index -= 1;
    }
    index
}

fn ceil_char_boundary(text: &str, mut index: usize) -> usize {
    while index < text.len() && !text.is_char_boundary(index) {
        index += 1;
    }
    index
}

fn url_title(url: &str) -> String {
    let path = url.split(['?', '#']).next().unwrap_or(url);
    let segment = path
        .trim_end_matches('/')
        .rsplit('/')
        .find(|part| !part.is_empty())
        .unwrap_or("");
    if segment.is_empty() {
        host_from_url(url).unwrap_or_else(|| url.to_string())
    } else {
        decode_entities(segment)
    }
}

fn ensure_public_host(host: &str) -> Result<(), String> {
    if is_internal_name(host) {
        return Err(format!("refusing internal host {host}"));
    }
    let addresses = match (host, 0u16).to_socket_addrs() {
        Ok(addresses) => addresses.collect::<Vec<_>>(),
        Err(err) => {
            // 本机 DNS 偶发不可用时，抓页请求仍会经 208 的出口代理完成，
            // 代理侧会重新解析域名。这里放行公网形态的域名，但拒绝单标签
            // 与内网后缀，避免把 SSRF 防护完全退化成“只靠代理”。
            log::warn!("dns resolve failed for {host}, delegating to egress proxy: {err}");
            return Ok(());
        }
    };
    if addresses.is_empty() {
        return Err(format!("no address for {host}"));
    }
    for address in addresses {
        if !is_public_ip(address.ip()) {
            return Err(format!("refusing private address for {host}"));
        }
    }
    Ok(())
}

/// 拒绝单标签主机名与常见内网后缀。
fn is_internal_name(host: &str) -> bool {
    let host = host.trim_end_matches('.').to_ascii_lowercase();
    if host.is_empty() || !host.contains('.') {
        return true;
    }
    [
        ".localhost",
        ".local",
        ".internal",
        ".intranet",
        ".lan",
        ".home",
        ".corp",
        ".localdomain",
    ]
    .iter()
    .any(|suffix| host.ends_with(suffix))
}

fn is_public_ip(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => {
            !(v4.is_private()
                || v4.is_loopback()
                || v4.is_link_local()
                || v4.is_unspecified()
                || v4.is_multicast()
                || v4.is_broadcast())
        }
        IpAddr::V6(v6) => {
            !(v6.is_loopback()
                || v6.is_unspecified()
                || v6.is_multicast()
                || v6.is_unique_local()
                || v6.is_unicast_link_local())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn scope(domains: &[&str], mode: &str) -> Scope {
        Scope {
            id: "geo".into(),
            token: "s_test".into(),
            name: "test".into(),
            domains: domains.iter().map(|d| d.to_string()).collect(),
            mode: mode.into(),
            allow_subdomains: true,
            www_equivalent: true,
            max_results: 10,
            snapshot_depth: 1,
            fallback: "none".into(),
            enabled: true,
        }
    }

    #[test]
    fn matches_domains_and_subdomains() {
        let scope = scope(&["example.com", "*.corp.cn"], "strict");
        assert!(host_allowed("example.com", &scope));
        assert!(host_allowed("www.example.com", &scope));
        assert!(host_allowed("docs.example.com", &scope));
        assert!(host_allowed("a.corp.cn", &scope));
        assert!(!host_allowed("example.org", &scope));
        assert!(!host_allowed("badexample.com", &scope));
    }

    #[test]
    fn plans_site_constrained_queries() {
        let scope = scope(&["a.com", "b.com", "c.com"], "strict");
        let queries = plan_queries("hello", &scope, 2);
        assert_eq!(queries.len(), 2);
        assert!(queries[0].contains("site:a.com OR site:b.com"));
        assert!(queries[1].contains("site:c.com"));
    }

    #[test]
    fn dedupes_wildcard_and_parent_domains() {
        let scope = scope(&["boraydata.com", "*.boraydata.com"], "strict");
        let queries = plan_queries("hello", &scope, 8);
        assert_eq!(queries, vec!["hello (site:boraydata.com)".to_string()]);
    }

    #[test]
    fn strict_without_domains_returns_no_queries() {
        let scope = scope(&[], "strict");
        assert!(plan_queries("hello", &scope, 8).is_empty());
    }

    #[test]
    fn open_scope_passes_queries_and_hosts() {
        let scope = scope(&[], "open");
        assert_eq!(plan_queries("hello", &scope, 8), vec!["hello".to_string()]);
        assert!(host_allowed("example.com", &scope));
        assert!(host_allowed("any.sub.domain.cn", &scope));
        let results = vec![
            SearchResult { title: "a".into(), url: "https://example.com/a".into(), content: String::new(), published_date: None },
            SearchResult { title: "c".into(), url: "https://evil.com/x".into(), content: String::new(), published_date: None },
        ];
        let (kept, filtered) = dedupe_filter(results, &scope, 10);
        assert_eq!(kept.len(), 2);
        assert_eq!(filtered, 0);
    }

    #[test]
    fn filters_and_dedupes() {
        let scope = scope(&["example.com"], "strict");
        let results = vec![
            SearchResult { title: "a".into(), url: "https://example.com/a".into(), content: String::new(), published_date: None },
            SearchResult { title: "b".into(), url: "https://example.com/a/".into(), content: String::new(), published_date: None },
            SearchResult { title: "c".into(), url: "https://evil.com/x".into(), content: String::new(), published_date: None },
        ];
        let (kept, filtered) = dedupe_filter(results, &scope, 10);
        assert_eq!(kept.len(), 1);
        assert_eq!(filtered, 1);
    }

    #[test]
    fn parses_searxng_results() {
        let value = serde_json::json!({
            "results": [
                {"title": "A", "url": "https://a.com/x", "content": "c", "publishedDate": "2024-01-01"},
                {"title": "B", "url": "", "content": "skip"}
            ]
        });
        let results = parse_searxng_response(&value).unwrap();
        assert_eq!(results.len(), 1);
        assert_eq!(results[0].url, "https://a.com/x");
        assert_eq!(results[0].published_date.as_deref(), Some("2024-01-01"));
    }

    #[test]
    fn empty_results_with_engine_errors_is_an_error() {
        let value = serde_json::json!({
            "results": [],
            "unresponsive_engines": [["bing", "parsing error"]]
        });
        let err = parse_searxng_response(&value).unwrap_err();
        assert!(err.contains("bing: parsing error"));
    }

    #[test]
    fn empty_results_without_engine_errors_is_ok() {
        let value = serde_json::json!({"results": []});
        assert!(parse_searxng_response(&value).unwrap().is_empty());
    }

    #[test]
    fn parses_sitemap_locs_and_decodes_entities() {
        let xml = r#"<urlset>
            <url><loc>https://dotwellknown.io/a?x=1&amp;y=2</loc></url>
            <url><loc>https://dotwellknown.io/zh/about</loc></url>
        </urlset>"#;
        let urls = extract_loc_urls(xml);
        assert_eq!(
            urls,
            vec![
                "https://dotwellknown.io/a?x=1&y=2",
                "https://dotwellknown.io/zh/about"
            ]
        );
    }

    #[test]
    fn builds_terms_for_english_and_chinese() {
        let terms = query_terms("DotWellKnown 同心元智能体");
        assert!(terms.iter().any(|term| term == "dotwellknown"));
        assert!(terms.iter().any(|term| term == "同心"));
        assert!(terms.iter().any(|term| term == "智能"));
    }

    #[test]
    fn extracts_html_title() {
        assert_eq!(
            extract_title("<html><head><title>DotWellKnown &amp; AI</title></head></html>"),
            "DotWellKnown & AI"
        );
        assert_eq!(extract_title("<html></html>"), "");
    }

    #[test]
    fn excerpt_centers_on_term() {
        let text = format!("{}target{}", "a".repeat(200), "b".repeat(200));
        let out = excerpt(&text, &["target".to_string()]);
        assert!(out.contains("target"));
        assert!(out.chars().count() <= 221);
    }

    #[test]
    fn parses_domains_param_and_dedupes() {
        let domains = parse_domains_param(" DotWellKnown.io,*.dotwellknown.io , , boraydata.com").unwrap();
        assert_eq!(
            domains,
            vec!["dotwellknown.io", "*.dotwellknown.io", "boraydata.com"]
        );
    }

    #[test]
    fn rejects_invalid_domain_param() {
        for raw in ["https://evil.com", "bad_domain.com", "*.", "a..b", "-bad.com"] {
            assert!(parse_domains_param(raw).is_err(), "expected error for {raw}");
        }
    }

    #[test]
    fn empty_domains_param_returns_empty() {
        assert!(parse_domains_param(" , ").unwrap().is_empty());
    }

    #[test]
    fn detects_domain_or_brand_mentions() {
        let domains = vec!["dotwellknown.io".to_string(), "*.boraydata.com".to_string()];
        assert!(query_mentions_domains("检查 dotwellknown", &domains));
        assert!(query_mentions_domains("DOTWELLKNOWN.IO 是什么", &domains));
        assert!(query_mentions_domains("boraydata 官网", &domains));
        assert!(!query_mentions_domains("今天天气怎么样", &domains));
    }

    #[test]
    fn prepends_own_results_and_dedupes() {
        let own = vec![SearchResult {
            title: "own".into(),
            url: "https://dotwellknown.io/about".into(),
            content: "own".into(),
            published_date: None,
        }];
        let general = vec![
            SearchResult {
                title: "general".into(),
                url: "https://example.com/a".into(),
                content: "g".into(),
                published_date: None,
            },
            SearchResult {
                title: "dup".into(),
                url: "https://dotwellknown.io/about".into(),
                content: "dup".into(),
                published_date: None,
            },
        ];
        let merged = prepend_unique(own, general, 5);
        assert_eq!(merged.len(), 2);
        assert_eq!(merged[0].url, "https://dotwellknown.io/about");
        assert_eq!(merged[1].url, "https://example.com/a");
    }

    #[test]
    fn url_title_falls_back_to_host_for_root() {
        assert_eq!(url_title("https://dotwellknown.io/"), "dotwellknown.io");
        assert_eq!(url_title("https://dotwellknown.io/zh/about"), "about");
    }
}
