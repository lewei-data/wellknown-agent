//! Scoped search: domain allowlists, query planning, SearXNG client and
//! post-filtering. Network calls are blocking; callers wrap them in
//! `spawn_blocking`.

use crate::models::{Scope, SearchResult};
use crate::snapshot::html_to_text;
use percent_encoding::{utf8_percent_encode, NON_ALPHANUMERIC};
use serde_json::Value;
use std::io::Read;
use std::net::{IpAddr, ToSocketAddrs};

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

pub struct FetchedPage {
    pub final_url: String,
    pub status: u16,
    pub content_type: String,
    pub text: String,
}

pub fn fetch_page(
    agent: &ureq::Agent,
    url: &str,
    max_bytes: usize,
) -> Result<FetchedPage, String> {
    let host = host_from_url(url).ok_or_else(|| "invalid page url".to_string())?;
    ensure_public_host(&host)?;

    let response = agent
        .get(url)
        .set(
            "User-Agent",
            "Mozilla/5.0 (compatible; agent-gateway/0.1; +https://ai.boraydata.com/agent)",
        )
        .call()
        .map_err(|err| match err {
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
    let text = if content_type.contains("html") {
        html_to_text(&raw)
    } else {
        raw
    };

    Ok(FetchedPage {
        final_url,
        status,
        content_type,
        text,
    })
}

fn ensure_public_host(host: &str) -> Result<(), String> {
    let addresses = (host, 0u16)
        .to_socket_addrs()
        .map_err(|e| format!("resolve {host}: {e}"))?;
    let mut any = false;
    for address in addresses {
        any = true;
        if !is_public_ip(address.ip()) {
            return Err(format!("refusing private address for {host}"));
        }
    }
    if !any {
        return Err(format!("no address for {host}"));
    }
    Ok(())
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
}
