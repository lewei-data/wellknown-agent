//! URL canonicalisation and stable hashing.
//!
//! Canonical form is what we store in `crawl_task.url` and hash into `url_sha`;
//! it must be stable across runs so that re-crawls dedupe instead of growing the
//! queue.

use sha2::{Digest, Sha256};
use url::Url;

/// Query parameters that never change the document identity.
const TRACKING_KEYS: &[&str] = &[
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "gclid",
    "fbclid",
    "msclkid",
    "yclid",
    "_hsenc",
    "_hsmi",
    "spm",
    "scm",
    "from",
];

/// Join `href` against `base` and canonicalise the result.
/// Returns `None` for non-http(s), mailto:, javascript: and malformed links.
pub fn canonicalize(base: &str, href: &str) -> Option<String> {
    let base = Url::parse(base).ok()?;
    let joined = base.join(href.trim()).ok()?;
    normalize_url(joined)
}

/// Canonicalise an absolute URL.
pub fn normalize_abs(url: &str) -> Option<String> {
    let parsed = Url::parse(url).ok()?;
    normalize_url(parsed)
}

fn normalize_url(mut u: Url) -> Option<String> {
    match u.scheme() {
        "http" | "https" => {}
        _ => return None,
    }
    u.set_fragment(None);

    let default_port = match u.scheme() {
        "http" => 80,
        _ => 443,
    };
    if u.port() == Some(default_port) {
        let _ = u.set_port(None);
    }

    if u.query().is_some() {
        let mut pairs: Vec<(String, String)> = u
            .query_pairs()
            .filter(|(k, _)| !TRACKING_KEYS.contains(&k.as_ref()))
            .map(|(k, v)| (k.into_owned(), v.into_owned()))
            .collect();
        if pairs.is_empty() {
            u.set_query(None);
        } else {
            pairs.sort();
            let mut ser = url::form_urlencoded::Serializer::new(String::new());
            for (k, v) in &pairs {
                ser.append_pair(k, v);
            }
            u.set_query(Some(&ser.finish()));
        }
    }

    // `Url` already lowercases host and punycodes it; drop the trailing dot.
    if let Some(host) = u.host_str().map(|h| h.trim_end_matches('.').to_string()) {
        let _ = u.set_host(Some(&host));
    }
    Some(u.to_string())
}

/// Host (with port stripped) of an absolute URL.
pub fn host_of(url: &str) -> Option<String> {
    Url::parse(url).ok()?.host_str().map(|h| h.to_string())
}

/// Path + query, as used for robots.txt matching.
pub fn path_and_query(url: &str) -> String {
    match Url::parse(url) {
        Ok(u) => {
            let mut s = u.path().to_string();
            if s.is_empty() {
                s.push('/');
            }
            if let Some(q) = u.query() {
                s.push('?');
                s.push_str(q);
            }
            s
        }
        Err(_) => "/".to_string(),
    }
}

/// eTLD+1 approximation used for grouping hosts. This is deliberately naive:
/// `a.b.com` -> `b.com`, but `example.co.uk` -> `co.uk`. The crawler only uses
/// it for politeness grouping, so being conservative is acceptable; a real
/// public-suffix list can replace it in P1.
pub fn registrable_of(host: &str) -> String {
    let host = host.trim_end_matches('.').to_ascii_lowercase();
    let parts: Vec<&str> = host.split('.').collect();
    if parts.len() <= 2 {
        return host;
    }
    let last2 = format!("{}.{}", parts[parts.len() - 2], parts[parts.len() - 1]);
    let two_level_suffixes = [
        "co.uk", "org.uk", "ac.uk", "gov.uk", "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn",
        "com.hk", "com.tw", "co.jp", "co.kr", "com.au", "com.sg",
    ];
    if two_level_suffixes.contains(&last2.as_str()) && parts.len() >= 3 {
        format!(
            "{}.{}.{}",
            parts[parts.len() - 3],
            parts[parts.len() - 2],
            parts[parts.len() - 1]
        )
    } else {
        last2
    }
}

pub fn sha256_hex(input: &[u8]) -> String {
    let mut h = Sha256::new();
    h.update(input);
    hex(&h.finalize())
}

pub fn url_sha(url: &str) -> [u8; 32] {
    let mut h = Sha256::new();
    h.update(url.as_bytes());
    let out = h.finalize();
    let mut buf = [0u8; 32];
    buf.copy_from_slice(&out);
    buf
}

/// 64-bit fingerprint used as `page_version.url_hash` (partition-friendly).
pub fn url_hash64(url: &str) -> u64 {
    let d = url_sha(url);
    u64::from_be_bytes([d[0], d[1], d[2], d[3], d[4], d[5], d[6], d[7]])
}

fn hex(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        s.push(HEX[(b >> 4) as usize] as char);
        s.push(HEX[(b & 0x0f) as usize] as char);
    }
    s
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strips_tracking_and_fragment() {
        let u = normalize_abs("HTTPS://Example.COM:443/a?utm_source=x&b=2&a=1#frag").unwrap();
        assert_eq!(u, "https://example.com/a?a=1&b=2");
    }

    #[test]
    fn joins_relative() {
        let u = canonicalize("https://example.com/dir/page.html", "../x?utm_medium=1").unwrap();
        assert_eq!(u, "https://example.com/x");
    }

    #[test]
    fn rejects_non_http() {
        assert!(canonicalize("https://a.com/", "mailto:x@y.com").is_none());
        assert!(canonicalize("https://a.com/", "javascript:void(0)").is_none());
    }

    #[test]
    fn registrable_handles_cn() {
        assert_eq!(registrable_of("www.boraydata.com"), "boraydata.com");
        assert_eq!(registrable_of("a.b.com.cn"), "b.com.cn");
        assert_eq!(registrable_of("localhost"), "localhost");
    }
}
