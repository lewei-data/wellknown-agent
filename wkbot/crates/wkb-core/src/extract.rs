//! Dependency-light HTML extraction.
//!
//! This is not a full HTML parser: it is the same regex pipeline the gateway uses
//! for snapshots, extended with the fields the GEO audit needs (JSON-LD blocks,
//! headings, visible-text length). Real DOM parsing lands with the render tier.

use crate::model::Extracted;
use crate::url_canon;
use regex::Regex;
use std::collections::HashSet;
use std::sync::OnceLock;

fn title_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"(?is)<title[^>]*>(.*?)</title>").unwrap())
}

fn block_res() -> &'static [Regex] {
    static R: OnceLock<Vec<Regex>> = OnceLock::new();
    R.get_or_init(|| {
        [
            r"(?is)<script[^>]*>.*?</script>",
            r"(?is)<style[^>]*>.*?</style>",
            r"(?is)<noscript[^>]*>.*?</noscript>",
            r"(?is)<svg[^>]*>.*?</svg>",
            r"(?is)<template[^>]*>.*?</template>",
            r"(?is)<!--.*?-->",
        ]
        .iter()
        .map(|p| Regex::new(p).unwrap())
        .collect()
    })
}

fn tag_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"(?is)<[^>]+>").unwrap())
}

fn a_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r#"(?is)<a\s[^>]*href\s*=\s*["']([^"']+)["']"#).unwrap())
}

fn meta_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"(?is)<meta\s[^>]*>").unwrap())
}

fn attr_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r#"(?i)([a-z_:][-a-z0-9_:.]*)\s*=\s*["']([^"']*)["']"#).unwrap())
}

fn jsonld_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| {
        Regex::new(
            r#"(?is)<script[^>]*type\s*=\s*["']application/ld\+json["'][^>]*>(.*?)</script>"#,
        )
        .unwrap()
    })
}

fn lang_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r#"(?is)<html[^>]*\blang\s*=\s*["']([^"']+)["']"#).unwrap())
}

fn h1_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r"(?is)<h1[\s>]").unwrap())
}

fn date_published_re() -> &'static Regex {
    static R: OnceLock<Regex> = OnceLock::new();
    R.get_or_init(|| Regex::new(r#"(?i)"datePublished"\s*:\s*"([^"]{4,40})""#).unwrap())
}

/// Extract everything the archive needs from a single HTML document.
pub fn extract(html: &str, base_url: &str) -> Extracted {
    let mut out = Extracted::default();

    out.title = title_re()
        .captures(html)
        .and_then(|c| c.get(1))
        .map(|m| clean_inline(m.as_str()))
        .unwrap_or_default();

    out.lang = lang_re()
        .captures(html)
        .and_then(|c| c.get(1))
        .map(|m| m.as_str().trim().to_ascii_lowercase())
        .unwrap_or_default();

    out.jsonld = jsonld_re()
        .captures_iter(html)
        .filter_map(|c| c.get(1))
        .map(|m| decode_entities(m.as_str().trim()))
        .filter(|s| !s.is_empty())
        .take(32)
        .collect();

    let blob = out.jsonld.join("\n");
    out.has_organization_schema =
        has_type(&blob, "Organization") || has_type(&blob, "LocalBusiness");
    out.has_faq_schema = has_type(&blob, "FAQPage") || has_type(&blob, "HowTo");

    if let Some(d) = date_published_re().captures(&blob) {
        out.published_at = d.get(1).map(|m| m.as_str().trim().to_string());
    }
    if out.published_at.is_none() {
        out.published_at = meta_publish_time(html);
    }

    let stripped = strip_blocks(html);
    out.h1_count = h1_re().find_iter(&stripped).count();

    let raw_text = tag_re().replace_all(&stripped, " ");
    out.text = normalize_text(&decode_entities(&raw_text));
    out.ssr_text_len = out.text.chars().count();
    out.has_faq_block = looks_like_faq(&out.text);

    if out.title.is_empty() {
        out.title = first_h1(&stripped).unwrap_or_default();
    }

    out.links = collect_links(html, base_url);
    out
}

fn strip_blocks(html: &str) -> String {
    let mut s = html.to_string();
    for re in block_res() {
        s = re.replace_all(&s, " ").into_owned();
    }
    s
}

fn collect_links(html: &str, base_url: &str) -> Vec<String> {
    let mut seen = HashSet::new();
    let mut links = Vec::new();
    for cap in a_re().captures_iter(html) {
        let Some(href) = cap.get(1) else { continue };
        let Some(abs) = url_canon::canonicalize(base_url, href.as_str()) else {
            continue;
        };
        if seen.insert(abs.clone()) {
            links.push(abs);
            if links.len() >= 2000 {
                break;
            }
        }
    }
    links
}

fn has_type(blob: &str, ty: &str) -> bool {
    // `"@type": "Organization"` / `"@type": ["Organization", "WebSite"]`
    blob.contains(&format!("\"{}\"", ty))
}

fn looks_like_faq(text: &str) -> bool {
    let lower = text.to_ascii_lowercase();
    text.contains("常见问题") || lower.contains("faq") || lower.contains("q&a")
}

fn first_h1(html: &str) -> Option<String> {
    let start = html.to_ascii_lowercase().find("<h1")?;
    let rest = &html[start..];
    let open_end = rest.find('>')?;
    let after = &rest[open_end + 1..];
    let close = after.to_ascii_lowercase().find("</h1>")?;
    Some(clean_inline(&after[..close]))
}

fn meta_publish_time(html: &str) -> Option<String> {
    for tag in meta_re().find_iter(html) {
        let mut key = None;
        let mut content = None;
        for cap in attr_re().captures_iter(tag.as_str()) {
            let name = cap.get(1).map(|m| m.as_str().to_ascii_lowercase());
            let value = cap.get(2).map(|m| m.as_str().to_string());
            match name.as_deref() {
                Some("property") | Some("name") | Some("itemprop") => key = value,
                Some("content") => content = value,
                _ => {}
            }
        }
        if let (Some(k), Some(v)) = (key, content) {
            let k = k.to_ascii_lowercase();
            if k.contains("published") || k == "date" || k == "pubdate" || k == "publishdate" {
                if (4..=40).contains(&v.len()) {
                    return Some(v);
                }
            }
        }
    }
    None
}

fn clean_inline(s: &str) -> String {
    normalize_text(&decode_entities(&tag_re().replace_all(s, " ")))
}

fn decode_entities(s: &str) -> String {
    if !s.contains('&') {
        return s.to_string();
    }
    let mut out = String::with_capacity(s.len());
    let mut rest = s;
    while let Some(idx) = rest.find('&') {
        out.push_str(&rest[..idx]);
        rest = &rest[idx..];
        let (decoded, consumed) = decode_one(rest);
        match decoded {
            Some(ch) => {
                out.push_str(&ch);
                rest = &rest[consumed..];
            }
            None => {
                out.push('&');
                rest = &rest[1..];
            }
        }
    }
    out.push_str(rest);
    out
}

fn decode_one(s: &str) -> (Option<&'static str>, usize) {
    const TABLE: &[(&str, &str)] = &[
        ("&nbsp;", " "),
        ("&amp;", "&"),
        ("&lt;", "<"),
        ("&gt;", ">"),
        ("&quot;", "\""),
        ("&#39;", "'"),
        ("&#x27;", "'"),
        ("&mdash;", "—"),
        ("&ndash;", "–"),
        ("&hellip;", "…"),
        ("&middot;", "·"),
        ("&copy;", "©"),
    ];
    for (pat, val) in TABLE {
        if s.starts_with(pat) {
            return (Some(val), pat.len());
        }
    }
    (None, 0)
}

fn normalize_text(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut last_space = true;
    for ch in s.chars() {
        if ch.is_whitespace() {
            if !last_space {
                out.push(' ');
                last_space = true;
            }
            continue;
        }
        // Drop the space between two CJK characters: "中 文" -> "中文".
        if is_cjk(ch) && out.ends_with(' ') {
            let prev_cjk = out.chars().rev().nth(1).map(is_cjk).unwrap_or(false);
            if prev_cjk {
                out.pop();
            }
        }
        out.push(ch);
        last_space = false;
    }
    while out.ends_with(' ') {
        out.pop();
    }
    out
}

fn is_cjk(ch: char) -> bool {
    matches!(ch as u32,
        0x3040..=0x30ff | 0x3400..=0x4dbf | 0x4e00..=0x9fff | 0xf900..=0xfaff | 0xff00..=0xffef)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn extracts_core_fields() {
        let html = r#"<html lang="zh-CN"><head>
            <title>柏睿数据 | 实时分析</title>
            <meta property="article:published_time" content="2026-11-02T08:00:00Z">
            <script type="application/ld+json">{"@type":"Organization","name":"Boray"}</script>
            <script type="application/ld+json">{"@type":"FAQPage"}</script>
        </head><body>
            <h1>产品</h1><script>var x = 1;</script>
            <p>柏睿数据 提供 实时 分析 数据库。</p>
            <a href="/about?utm_source=x">关于</a>
            <a href="https://example.com/x#top">外链</a>
        </body></html>"#;
        let e = extract(html, "https://www.boraydata.com/");
        assert_eq!(e.title, "柏睿数据 | 实时分析");
        assert_eq!(e.lang, "zh-cn");
        assert!(e.text.contains("柏睿数据提供实时分析数据库"));
        assert!(e.has_organization_schema);
        assert!(e.has_faq_schema);
        assert_eq!(e.h1_count, 1);
        assert_eq!(e.published_at.as_deref(), Some("2026-11-02T08:00:00Z"));
        assert!(e
            .links
            .contains(&"https://www.boraydata.com/about".to_string()));
        assert!(e.links.contains(&"https://example.com/x".to_string()));
        assert!(!e.text.contains("var x"));
    }

    #[test]
    fn decodes_entities() {
        let html = "<title>A &amp; B</title><p>x&nbsp;y</p>";
        let e = extract(html, "https://a.com/");
        assert_eq!(e.title, "A & B");
        assert!(e.text.contains("x y"));
    }
}
