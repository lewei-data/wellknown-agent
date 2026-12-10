//! 网页元数据抽取与 HTML→Markdown 转换。
//!
//! 网关跑在无公网出口的 206 上，依赖只能离线编译，因此这里不引入 HTML
//! 解析库，沿用项目已有的轻量处理风格：正则去掉噪声块，再按标签流式输出
//! Markdown。目标是给模型可读的正文，而不是像素级还原页面。

use regex::Regex;
use std::sync::OnceLock;
use url::Url;

pub struct PageMeta {
    pub title: String,
    pub site_name: Option<String>,
    pub site_icon: Option<String>,
    pub published_at: Option<String>,
}

fn re(pattern: &str) -> Regex {
    Regex::new(pattern).expect("valid static regex")
}

fn meta_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| re(r"(?is)<meta\b[^>]*>"))
}

fn link_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| re(r"(?is)<link\b[^>]*>"))
}

fn title_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| re(r"(?is)<title\b[^>]*>([\s\S]*?)</title\s*>"))
}

fn attr_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| re(r#"(?is)([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))"#))
}

fn noise_res() -> &'static Vec<Regex> {
    static RES: OnceLock<Vec<Regex>> = OnceLock::new();
    RES.get_or_init(|| {
        [
            "script", "style", "noscript", "svg", "iframe", "nav", "header", "footer", "aside",
            "form",
        ]
        .iter()
        .map(|tag| re(&format!(r"(?is)<{tag}\b[^>]*>[\s\S]*?(?:</{tag}\s*>|\z)")))
        .collect()
    })
}

fn block_re(tag: &str) -> Regex {
    re(&format!(r"(?is)<{tag}\b[^>]*>[\s\S]*?</{tag}\s*>"))
}

/// 从 HTML 中抽取标题、站点名、图标与发布时间。
pub fn extract_meta(html: &str, base_url: &str) -> PageMeta {
    let title = title_re()
        .captures(html)
        .and_then(|cap| cap.get(1))
        .map(|m| decode_entities(m.as_str().trim()))
        .unwrap_or_default();

    let mut site_name = None;
    let mut site_icon = None;
    let mut published_at = None;
    for tag in meta_re().find_iter(html) {
        let attrs = parse_attrs(tag.as_str());
        let key = attrs
            .get("property")
            .or_else(|| attrs.get("name"))
            .or_else(|| attrs.get("itemprop"))
            .map(|value| value.to_ascii_lowercase())
            .unwrap_or_default();
        let content = attrs
            .get("content")
            .map(|value| decode_entities(value.trim()))
            .unwrap_or_default();
        if content.is_empty() {
            continue;
        }
        match key.as_str() {
            "og:site_name" | "application-name" | "twitter:site" if site_name.is_none() => {
                site_name = Some(content);
            }
            "og:image" | "twitter:image" if site_icon.is_none() => {
                site_icon = resolve_url(base_url, &content);
            }
            "article:published_time"
            | "og:published_time"
            | "datepublished"
            | "pubdate"
            | "publishdate"
            | "date" => {
                if published_at.is_none() {
                    published_at = Some(content);
                }
            }
            _ => {}
        }
    }
    if published_at.is_none() {
        published_at = json_ld_date(html);
    }
    if site_icon.is_none() {
        for tag in link_re().find_iter(html) {
            let attrs = parse_attrs(tag.as_str());
            let rel = attrs
                .get("rel")
                .map(|value| value.to_ascii_lowercase())
                .unwrap_or_default();
            if rel.contains("icon") {
                if let Some(href) = attrs.get("href") {
                    site_icon = resolve_url(base_url, href);
                    if site_icon.is_some() {
                        break;
                    }
                }
            }
        }
    }
    PageMeta {
        title,
        site_name,
        site_icon,
        published_at,
    }
}

fn parse_attrs(tag: &str) -> std::collections::HashMap<String, String> {
    let mut out = std::collections::HashMap::new();
    for cap in attr_re().captures_iter(tag) {
        let Some(name) = cap.get(1) else { continue };
        let value = cap
            .get(2)
            .or_else(|| cap.get(3))
            .or_else(|| cap.get(4))
            .map(|m| m.as_str().to_string())
            .unwrap_or_default();
        out.entry(name.as_str().to_ascii_lowercase())
            .or_insert(value);
    }
    out
}

fn json_ld_date(html: &str) -> Option<String> {
    let marker = "\"datePublished\"";
    let start = html.find(marker)? + marker.len();
    let rest = &html[start..];
    let colon = rest.find(':')?;
    let rest = rest[colon + 1..].trim_start();
    let quote = rest.chars().next()?;
    if quote != '"' && quote != '\'' {
        return None;
    }
    let rest = &rest[1..];
    let end = rest.find(quote)?;
    let value = rest[..end].trim();
    (!value.is_empty()).then(|| value.to_string())
}

/// 去掉导航、页脚、脚本等噪声，并尽量缩小到正文容器。
pub fn extract_main_html(html: &str) -> String {
    let mut cleaned = html.to_string();
    for pattern in noise_res() {
        cleaned = pattern.replace_all(&cleaned, " ").to_string();
    }
    for tag in ["article", "main"] {
        if let Some(block) = block_re(tag).find(&cleaned) {
            if block.as_str().chars().count() > 80 {
                return block.as_str().to_string();
            }
        }
    }
    if let Some(block) = hinted_div(&cleaned) {
        return block;
    }
    if let Some(block) = block_re("body").find(&cleaned) {
        return block.as_str().to_string();
    }
    cleaned
}

fn hinted_div(html: &str) -> Option<String> {
    static OPEN: OnceLock<Regex> = OnceLock::new();
    let open = OPEN.get_or_init(|| re(r"(?is)<div\b[^>]*>"));
    for tag in open.find_iter(html) {
        let lower = tag.as_str().to_ascii_lowercase();
        if !["article", "content", "post", "entry", "main"]
            .iter()
            .any(|hint| lower.contains(hint))
        {
            continue;
        }
        let start = tag.end();
        let end = html.rfind("</div").unwrap_or(html.len());
        if end <= start {
            continue;
        }
        let block = &html[start..end];
        if block.chars().count() > 200 {
            return Some(block.to_string());
        }
    }
    None
}

/// 把 HTML 转成 Markdown。`base_url` 用于补全相对链接。
pub fn html_to_markdown(html: &str, base_url: &str) -> String {
    let mut out = String::with_capacity(html.len() / 2);
    let mut tag = String::new();
    let mut in_tag = false;
    let mut skip: Option<String> = None;
    let mut pre = false;
    let mut links: Vec<Option<String>> = Vec::new();

    for ch in html.chars() {
        if in_tag {
            if ch == '>' {
                in_tag = false;
                let raw = tag.trim().to_string();
                tag.clear();
                handle_tag(
                    &raw, &mut out, &mut skip, &mut pre, &mut links, base_url,
                );
            } else {
                tag.push(ch);
            }
            continue;
        }
        if ch == '<' {
            in_tag = true;
            tag.clear();
            continue;
        }
        if skip.is_some() {
            continue;
        }
        if pre || !ch.is_whitespace() {
            out.push(ch);
        } else {
            out.push(' ');
        }
    }

    if pre {
        out.push_str("\n```\n");
    }
    cleanup_markdown(&out)
}

fn handle_tag(
    raw: &str,
    out: &mut String,
    skip: &mut Option<String>,
    pre: &mut bool,
    links: &mut Vec<Option<String>>,
    base_url: &str,
) {
    if raw.is_empty() || raw.starts_with('!') || raw.starts_with('?') {
        return;
    }
    let closing = raw.starts_with('/');
    let body = raw.trim_start_matches('/');
    let name = body
        .split_whitespace()
        .next()
        .unwrap_or("")
        .trim_end_matches('/')
        .to_ascii_lowercase();

    if let Some(active) = skip.clone() {
        if closing && name == active {
            *skip = None;
        }
        return;
    }
    if !closing && matches!(name.as_str(), "script" | "style" | "noscript") {
        *skip = Some(name);
        return;
    }

    match name.as_str() {
        "br" => out.push('\n'),
        "p" | "div" | "section" | "article" | "main" | "tr" | "ul" | "ol" | "table"
        | "figure" => out.push_str("\n\n"),
        "h1" | "h2" | "h3" | "h4" | "h5" | "h6" => {
            if closing {
                out.push_str("\n\n");
            } else {
                let level = name[1..].parse::<usize>().unwrap_or(1).clamp(1, 6);
                out.push_str("\n\n");
                out.push_str(&"#".repeat(level));
                out.push(' ');
            }
        }
        "li" => {
            if closing {
                out.push('\n');
            } else {
                out.push_str("\n- ");
            }
        }
        "blockquote" => out.push_str(if closing { "\n" } else { "\n\n> " }),
        "hr" => out.push_str("\n\n---\n\n"),
        "pre" => {
            if closing {
                out.push_str("\n```\n\n");
                *pre = false;
            } else {
                out.push_str("\n\n```\n");
                *pre = true;
            }
        }
        "code" => {
            if !*pre {
                out.push('`');
            }
        }
        "strong" | "b" => out.push_str("**"),
        "em" | "i" => out.push('*'),
        "td" | "th" => out.push_str(" | "),
        "a" => {
            if closing {
                let href = links.pop().flatten();
                if let Some(href) = href {
                    out.push_str("](");
                    out.push_str(&href);
                    out.push(')');
                }
            } else {
                let attrs = parse_attrs(raw);
                let href = attrs
                    .get("href")
                    .and_then(|value| resolve_url(base_url, value))
                    .filter(|value| !value.is_empty());
                links.push(href.clone());
                if href.is_some() {
                    out.push('[');
                }
            }
        }
        "img" => {
            let attrs = parse_attrs(raw);
            let src = attrs.get("src").and_then(|value| resolve_url(base_url, value));
            if let Some(src) = src {
                let alt = attrs.get("alt").cloned().unwrap_or_default();
                out.push_str("\n![");
                out.push_str(&decode_entities(&alt));
                out.push_str("](");
                out.push_str(&src);
                out.push_str(")\n");
            }
        }
        _ => {}
    }
}

fn cleanup_markdown(raw: &str) -> String {
    let decoded = decode_entities(raw);
    let mut out = String::with_capacity(decoded.len());
    let mut blank = 0usize;
    for line in decoded.lines() {
        let line = line.trim_end();
        if line.trim().is_empty() {
            blank += 1;
            if blank <= 1 {
                out.push('\n');
            }
            continue;
        }
        blank = 0;
        out.push_str(line);
        out.push('\n');
    }
    out.trim().to_string()
}

fn resolve_url(base: &str, raw: &str) -> Option<String> {
    let raw = raw.trim();
    if raw.is_empty()
        || raw.starts_with("javascript:")
        || raw.starts_with("data:")
        || raw.starts_with("mailto:")
        || raw.starts_with('#')
    {
        return None;
    }
    if let Ok(joined) = Url::parse(base).and_then(|base| base.join(raw)) {
        return Some(joined.to_string());
    }
    if raw.starts_with("http://") || raw.starts_with("https://") {
        return Some(raw.to_string());
    }
    None
}

pub(crate) fn decode_entities(text: &str) -> String {
    text.replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", "\"")
        .replace("&#39;", "'")
        .replace("&apos;", "'")
        .replace("&mdash;", "-")
        .replace("&ndash;", "-")
        .replace("&hellip;", "…")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn extracts_meta_from_og_tags() {
        let html = r#"<html><head><title>标题 &amp; 副标题</title>
            <meta property="og:site_name" content="示例站点">
            <meta property="article:published_time" content="2026-06-01T10:00:00Z">
            <link rel="icon" href="/favicon.ico">
            <script type="application/ld+json">{"datePublished":"2026-05-01"}</script>
            </head><body></body></html>"#;
        let meta = extract_meta(html, "https://example.com/a/b");
        assert_eq!(meta.title, "标题 & 副标题");
        assert_eq!(meta.site_name.as_deref(), Some("示例站点"));
        assert_eq!(meta.site_icon.as_deref(), Some("https://example.com/favicon.ico"));
        assert_eq!(meta.published_at.as_deref(), Some("2026-06-01T10:00:00Z"));
    }

    #[test]
    fn prefers_article_and_drops_navigation() {
        let html = r#"<html><body><nav>导航</nav>
            <article><h1>正文标题</h1><p>第一段。</p><p>第二段。</p></article>
            <footer>页脚</footer></body></html>"#;
        let main = extract_main_html(html);
        assert!(main.contains("正文标题"));
        assert!(!main.contains("导航"));
        assert!(!main.contains("页脚"));
        let markdown = html_to_markdown(&main, "https://example.com/post");
        assert!(markdown.contains("# 正文标题"));
        assert!(markdown.contains("第一段。"));
    }

    #[test]
    fn converts_links_lists_and_code() {
        let html = r#"<div><p>见 <a href="/docs">文档</a></p>
            <ul><li>一</li><li>二</li></ul>
            <pre><code>let x = 1;

fn main() {}</code></pre>
            <img src="/a.png" alt="图"></div>"#;
        let md = html_to_markdown(html, "https://example.com/post");
        assert!(md.contains("[文档](https://example.com/docs)"));
        assert!(md.contains("- 一"));
        assert!(md.contains("```\nlet x = 1;"));
        assert!(md.contains("![图](https://example.com/a.png)"));
    }

    #[test]
    fn ignores_script_and_style() {
        let html = "<div><script>bad()</script><style>.a{}</style><p>保留</p></div>";
        let md = html_to_markdown(html, "https://example.com/");
        assert!(md.contains("保留"));
        assert!(!md.contains("bad"));
        assert!(!md.contains("a{}"));
    }
}
