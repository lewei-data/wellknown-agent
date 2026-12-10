//! Host authority, ported from `gateway/src/rank.rs` so that the crawler, the
//! search reranker and the GEO audit share one number.
//!
//! Scale: 4 政府/学术/标准组织, 3 官方文档与权威媒体, 2 行业媒体,
//! 1 普通站点, 0 低质/UGC, -1 未知.

const TIER4: &[&str] = &[
    ".gov",
    ".gov.cn",
    ".edu",
    ".edu.cn",
    ".ac.cn",
    ".mil",
    "who.int",
    "un.org",
    "w3.org",
    "ietf.org",
    "rfc-editor.org",
    "iso.org",
    "ieee.org",
    "ieee.org.cn",
    "acm.org",
    "nature.com",
    "science.org",
];

const TIER3: &[&str] = &[
    "github.com",
    "developer.mozilla.org",
    "docs.microsoft.com",
    "learn.microsoft.com",
    "developer.apple.com",
    "developer.android.com",
    "cloud.google.com",
    "kubernetes.io",
    "rust-lang.org",
    "python.org",
    "go.dev",
    "golang.org",
    "openai.com",
    "anthropic.com",
    "deepmind.google",
    "arxiv.org",
    "reuters.com",
    "bloomberg.com",
    "ft.com",
    "wsj.com",
    "xinhuanet.com",
    "people.com.cn",
];

const TIER2: &[&str] = &[
    "36kr.com",
    "infoq.cn",
    "infoq.com",
    "techcrunch.com",
    "theverge.com",
    "sspai.com",
    "huxiu.com",
    "leiphone.com",
    "jiqizhixin.com",
    "qbitai.com",
];

const TIER0: &[&str] = &["tieba.baidu.com", "zhidao.baidu.com", "wenku.baidu.com"];

pub fn authority_for(host: &str) -> i32 {
    let host = host.trim_end_matches('.').to_ascii_lowercase();
    if TIER0.iter().any(|s| host_matches(&host, s)) {
        return 0;
    }
    if TIER4.iter().any(|s| host_matches(&host, s)) {
        return 4;
    }
    if TIER3.iter().any(|s| host_matches(&host, s)) {
        return 3;
    }
    if TIER2.iter().any(|s| host_matches(&host, s)) {
        return 2;
    }
    if host.is_empty() {
        -1
    } else {
        1
    }
}

fn host_matches(host: &str, suffix: &str) -> bool {
    if suffix.starts_with('.') {
        host.ends_with(suffix) || host == &suffix[1..]
    } else {
        host == suffix || host.ends_with(&format!(".{}", suffix))
    }
}

/// Map 0..=4 to the GEO 0..=6 sub-score.
pub fn authority_score6(host: &str) -> u8 {
    let a = authority_for(host).max(0);
    ((a as f32 / 4.0) * 6.0).round() as u8
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tiers() {
        assert_eq!(authority_for("www.miit.gov.cn"), 4);
        assert_eq!(authority_for("mit.edu"), 4);
        assert_eq!(authority_for("github.com"), 3);
        assert_eq!(authority_for("36kr.com"), 2);
        assert_eq!(authority_for("example.com"), 1);
        assert_eq!(authority_for("tieba.baidu.com"), 0);
    }

    #[test]
    fn score_mapping() {
        assert_eq!(authority_score6("mit.edu"), 6);
        assert_eq!(authority_score6("example.com"), 2); // 1/4*6 = 1.5 -> 2
    }
}
