//! 检索结果增强：权威度分级、归一化相关性分数、摘要与发布时间归一化。

/// 域名权威度：4 政府/学术/标准组织，3 官方文档与权威媒体，2 行业媒体，
/// 1 普通站点，0 低质/UGC，-1 未知。与 DeepSeek 的 authority 语义保持一致。
pub fn authority_for(host: &str) -> i32 {
    let host = host.trim().trim_end_matches('.').to_ascii_lowercase();
    if host.is_empty() {
        return -1;
    }
    if ends_with_any(
        &host,
        &[
            ".gov", ".gov.cn", ".edu", ".edu.cn", ".mil", ".ac.cn", ".org.cn",
        ],
    ) || matches_host(
        &host,
        &[
            "who.int",
            "un.org",
            "oecd.org",
            "worldbank.org",
            "imf.org",
            "europa.eu",
            "nist.gov",
            "ietf.org",
            "w3.org",
            "rfc-editor.org",
            "stats.gov.cn",
        ],
    ) {
        return 4;
    }
    if matches_host(
        &host,
        &[
            "deepseek.com",
            "openai.com",
            "anthropic.com",
            "google.com",
            "microsoft.com",
            "apple.com",
            "github.com",
            "huggingface.co",
            "python.org",
            "rust-lang.org",
            "mozilla.org",
            "kernel.org",
            "apache.org",
            "xinhuanet.com",
            "people.com.cn",
            "reuters.com",
            "apnews.com",
            "bbc.com",
            "ft.com",
            "wsj.com",
            "nytimes.com",
            "economist.com",
            "caixin.com",
            "yicai.com",
            "cls.cn",
            "stcn.com",
            "wikipedia.org",
        ],
    ) || host.starts_with("docs.")
        || host.starts_with("developer.")
        || host.starts_with("developers.")
    {
        return 3;
    }
    if matches_host(
        &host,
        &[
            "36kr.com",
            "jiqizhixin.com",
            "thepaper.cn",
            "ifeng.com",
            "sina.com.cn",
            "sohu.com",
            "163.com",
            "qq.com",
            "cnblogs.com",
            "infoq.cn",
            "oschina.net",
            "stackoverflow.com",
        ],
    ) {
        return 2;
    }
    if matches_host(
        &host,
        &[
            "zhihu.com",
            "weibo.com",
            "tieba.baidu.com",
            "douban.com",
            "xiaohongshu.com",
            "bilibili.com",
            "csdn.net",
            "juejin.cn",
            "medium.com",
            "reddit.com",
            "quora.com",
            "baike.baidu.com",
            "baike.so.com",
        ],
    ) {
        return 0;
    }
    -1
}

fn matches_host(host: &str, list: &[&str]) -> bool {
    list.iter().any(|item| {
        host == *item
            || (host.len() > item.len() && host.ends_with(item) && host[..host.len() - item.len()].ends_with('.'))
    })
}

fn ends_with_any(host: &str, suffixes: &[&str]) -> bool {
    suffixes.iter().any(|suffix| host.ends_with(suffix))
}

/// 归一化相关性分数，映射到 0–3，≥1.5 视为优质结果。
pub fn rerank_score(
    title: &str,
    text: &str,
    terms: &[String],
    engine_rank: usize,
    total: usize,
    authority: i32,
    published_at: Option<&str>,
    now_days: i64,
) -> f64 {
    let title_lower = title.to_lowercase();
    let text_lower = text.to_lowercase();
    let coverage = |haystack: &str| {
        if terms.is_empty() {
            0.0
        } else {
            terms.iter().filter(|term| haystack.contains(term.as_str())).count() as f64
                / terms.len() as f64
        }
    };
    let title_score = coverage(&title_lower);
    let body_score = coverage(&text_lower);
    let position = if total > 1 {
        1.0 - engine_rank as f64 / total as f64
    } else {
        1.0
    };
    let authority_score = match authority {
        4 => 1.0,
        3 => 0.85,
        2 => 0.65,
        1 => 0.45,
        0 => 0.15,
        _ => 0.5,
    };
    let freshness = freshness(published_at, now_days);
    let score = 0.35 * title_score
        + 0.25 * body_score
        + 0.15 * position
        + 0.15 * authority_score
        + 0.10 * freshness;
    (score * 3.0 * 100.0).round().clamp(0.0, 300.0) / 100.0
}

/// 时间越新分数越高；未知发布时间给中性值。
fn freshness(published_at: Option<&str>, now_days: i64) -> f64 {
    let Some(days) = published_at.and_then(parse_days) else {
        return 0.5;
    };
    let age = (now_days - days).max(0);
    match age {
        0..=30 => 1.0,
        31..=180 => 0.8,
        181..=365 => 0.6,
        366..=1095 => 0.4,
        _ => 0.2,
    }
}

/// 截取与查询词相关的短摘要（约 100–200 字）。
pub fn snippet(text: &str, terms: &[String]) -> String {
    let text = collapse_ws(text);
    if text.is_empty() {
        return String::new();
    }
    let lower = text.to_lowercase();
    let mut best: Option<usize> = None;
    for term in terms {
        if let Some(pos) = lower.find(term.as_str()) {
            best = Some(best.map_or(pos, |current| current.min(pos)));
        }
    }
    let start = best
        .map(|pos| floor_boundary(&text, pos.saturating_sub(60)))
        .unwrap_or(0);
    let tail: String = text[start..].chars().take(200).collect();
    let mut out = tail.trim().to_string();
    if start > 0 {
        out = format!("…{out}");
    }
    if text.chars().count() > start + out.chars().count() {
        out.push('…');
    }
    out
}

/// 生成 600–800 字的抽取式长摘要，优先包含查询词的句子。
pub fn summary(text: &str, terms: &[String]) -> String {
    let text = collapse_ws(text);
    if text.is_empty() {
        return String::new();
    }
    let sentences = split_sentences(&text);
    if sentences.is_empty() {
        return text.chars().take(800).collect();
    }
    let mut scored: Vec<(usize, usize, f64)> = sentences
        .iter()
        .enumerate()
        .filter(|(_, sentence)| sentence.chars().count() >= 8)
        .map(|(index, sentence)| {
            let lower = sentence.to_lowercase();
            let hits = terms.iter().filter(|term| lower.contains(term.as_str())).count() as f64;
            (index, sentence.chars().count(), hits)
        })
        .collect();
    scored.sort_by(|a, b| b.2.partial_cmp(&a.2).unwrap_or(std::cmp::Ordering::Equal));
    let mut picked: Vec<usize> = Vec::new();
    let mut chars = 0usize;
    for (index, len, _) in scored {
        if chars >= 600 {
            break;
        }
        picked.push(index);
        chars += len;
    }
    picked.sort_unstable();
    let mut out = String::new();
    for index in picked {
        if !out.is_empty() {
            out.push(' ');
        }
        out.push_str(&sentences[index]);
        if out.chars().count() >= 800 {
            break;
        }
    }
    let mut out: String = out.chars().take(800).collect();
    if text.chars().count() > out.chars().count() {
        out.push('…');
    }
    out
}

/// 从正文中挑出与查询词最相关的句子，供核查证据使用。
pub fn evidence_sentences(text: &str, terms: &[String], max: usize) -> Vec<String> {
    let text = collapse_ws(text);
    let mut scored: Vec<(usize, f64, String)> = split_sentences(&text)
        .into_iter()
        .enumerate()
        .filter(|(_, sentence)| sentence.chars().count() >= 10)
        .map(|(index, sentence)| {
            let lower = sentence.to_lowercase();
            let hits = terms
                .iter()
                .filter(|term| lower.contains(term.as_str()))
                .count() as f64;
            (index, hits, sentence)
        })
        .collect();
    scored.sort_by(|a, b| {
        b.1.partial_cmp(&a.1)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then(a.0.cmp(&b.0))
    });
    scored
        .into_iter()
        .take(max)
        .map(|(_, _, sentence)| {
            let mut out: String = sentence.chars().take(300).collect();
            if sentence.chars().count() > 300 {
                out.push('…');
            }
            out
        })
        .collect()
}

fn split_sentences(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut current = String::new();
    for ch in text.chars() {
        current.push(ch);
        if matches!(ch, '。' | '！' | '？' | '；' | '.' | '!' | '?' | ';') && current.chars().count() >= 6 {
            out.push(current.trim().to_string());
            current.clear();
        }
    }
    if !current.trim().is_empty() {
        out.push(current.trim().to_string());
    }
    out
}

fn collapse_ws(text: &str) -> String {
    text.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn floor_boundary(text: &str, mut index: usize) -> usize {
    while index > 0 && !text.is_char_boundary(index) {
        index -= 1;
    }
    index
}

fn pad_date(raw: String) -> String {
    let split = raw.find(['T', ' ']).unwrap_or(raw.len());
    let (head, rest) = raw.split_at(split);
    let parts: Vec<&str> = head.split('-').collect();
    if parts.len() != 3
        || parts
            .iter()
            .any(|part| part.is_empty() || !part.chars().all(|ch| ch.is_ascii_digit()))
    {
        return raw;
    }
    format!("{}-{:0>2}-{:0>2}{rest}", parts[0], parts[1], parts[2])
}

/// 把常见发布时间格式归一化为 RFC3339（UTC）。
pub fn normalize_date(raw: &str) -> Option<String> {
    let raw = raw.trim();
    if raw.len() < 8 {
        return None;
    }
    let normalized = pad_date(
        raw.replace('年', "-")
            .replace('月', "-")
            .replace("日", "")
            .replace('/', "-"),
    );
    let bytes = normalized.as_bytes();
    if bytes.len() < 10 || bytes[4] != b'-' || bytes[7] != b'-' {
        return None;
    }
    if !bytes[..10]
        .iter()
        .enumerate()
        .all(|(index, byte)| matches!(index, 4 | 7) || byte.is_ascii_digit())
    {
        return None;
    }
    let date = &normalized[..10];
    if normalized.len() >= 19 && matches!(bytes[10], b'T' | b' ') {
        let time = &normalized[11..19];
        if time.as_bytes()[2] != b':' || time.as_bytes()[5] != b':' {
            return Some(format!("{date}T00:00:00+00:00"));
        }
        let tz = if normalized.ends_with('Z') {
            "+00:00".to_string()
        } else if normalized.len() > 19
            && matches!(normalized.as_bytes()[19], b'+' | b'-')
        {
            normalized[19..].trim().to_string()
        } else {
            "+00:00".to_string()
        };
        return Some(format!("{date}T{time}{tz}"));
    }
    Some(format!("{date}T00:00:00+00:00"))
}

/// 当前 UTC 天数，用于时效打分。
pub fn today_days() -> i64 {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|value| value.as_secs() as i64)
        .unwrap_or(0);
    secs.div_euclid(86_400)
}

fn parse_days(date: &str) -> Option<i64> {
    let date = date.get(..10)?;
    let year: i64 = date.get(0..4)?.parse().ok()?;
    let month: i64 = date.get(5..7)?.parse().ok()?;
    let day: i64 = date.get(8..10)?.parse().ok()?;
    if !(1..=12).contains(&month) || !(1..=31).contains(&day) {
        return None;
    }
    // Howard Hinnant 的 days_from_civil。
    let year = if month <= 2 { year - 1 } else { year };
    let era = if year >= 0 { year } else { year - 399 } / 400;
    let yoe = year - era * 400;
    let mp = (month + 9) % 12;
    let doy = (153 * mp + 2) / 5 + day - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    Some(era * 146_097 + doe - 719_468)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn classifies_authority() {
        assert_eq!(authority_for("www.gov.cn"), 4);
        assert_eq!(authority_for("docs.deepseek.com"), 3);
        assert_eq!(authority_for("36kr.com"), 2);
        assert_eq!(authority_for("zhihu.com"), 0);
        assert_eq!(authority_for("unknown-blog.xyz"), -1);
    }

    #[test]
    fn normalizes_common_dates() {
        assert_eq!(
            normalize_date("2026-06-01T10:00:00Z").as_deref(),
            Some("2026-06-01T10:00:00+00:00")
        );
        assert_eq!(
            normalize_date("2026-06-01").as_deref(),
            Some("2026-06-01T00:00:00+00:00")
        );
        assert_eq!(
            normalize_date("2026年6月1日").as_deref(),
            Some("2026-06-01T00:00:00+00:00")
        );
        assert_eq!(normalize_date("not-a-date"), None);
    }

    #[test]
    fn snippet_centers_on_term() {
        let text = format!("{}目标内容{}", "a".repeat(100), "b".repeat(300));
        let out = snippet(&text, &["目标内容".to_string()]);
        assert!(out.contains("目标内容"));
        assert!(out.chars().count() <= 202);
    }

    #[test]
    fn summary_prefers_matching_sentences() {
        let text = "无关内容。这里包含关键词的句子。另一个关键词句子。结尾。";
        let out = summary(text, &["关键词".to_string()]);
        assert!(out.contains("关键词"));
    }

    #[test]
    fn score_stays_in_range() {
        let terms = vec!["rust".to_string()];
        let score = rerank_score("Rust 教程", "Rust 是一门语言", &terms, 0, 10, 3, None, 0);
        assert!((0.0..=3.0).contains(&score));
        assert!(score >= 1.5);
    }
}
