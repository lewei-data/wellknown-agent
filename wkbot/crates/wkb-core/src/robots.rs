//! Minimal robots.txt parser: user-agent groups, allow/disallow with `*` and `$`,
//! `Crawl-delay`, and sitemap discovery.
//!
//! We only need enough to be polite and to answer one GEO question: does this
//! site let the main AI crawlers in?

#[derive(Debug, Clone, Default)]
pub struct Robots {
    groups: Vec<Group>,
    sitemaps: Vec<String>,
}

#[derive(Debug, Clone, Default)]
struct Group {
    agents: Vec<String>,
    rules: Vec<Rule>,
    crawl_delay_ms: Option<u64>,
}

#[derive(Debug, Clone)]
struct Rule {
    allow: bool,
    pattern: String,
}

impl Robots {
    pub fn parse(text: &str) -> Self {
        let mut out = Robots::default();
        let mut group = Group::default();
        let mut last_was_agent = false;

        for raw in text.lines() {
            let line = raw.split('#').next().unwrap_or("").trim();
            if line.is_empty() {
                if !group.agents.is_empty() {
                    out.groups.push(std::mem::take(&mut group));
                }
                last_was_agent = false;
                continue;
            }
            let Some((key, value)) = line.split_once(':') else {
                continue;
            };
            let key = key.trim().to_ascii_lowercase();
            let value = value.trim();
            match key.as_str() {
                "user-agent" => {
                    if !last_was_agent && !group.agents.is_empty() {
                        out.groups.push(std::mem::take(&mut group));
                    }
                    group.agents.push(value.to_ascii_lowercase());
                    last_was_agent = true;
                }
                "disallow" | "allow" => {
                    last_was_agent = false;
                    group.rules.push(Rule {
                        allow: key == "allow",
                        pattern: value.to_string(),
                    });
                }
                "crawl-delay" => {
                    last_was_agent = false;
                    if let Ok(secs) = value.parse::<f64>() {
                        if secs > 0.0 {
                            group.crawl_delay_ms = Some((secs * 1000.0) as u64);
                        }
                    }
                }
                "sitemap" => {
                    if !value.is_empty() {
                        out.sitemaps.push(value.to_string());
                    }
                }
                _ => {}
            }
        }
        if !group.agents.is_empty() {
            out.groups.push(group);
        }
        out
    }

    pub fn sitemaps(&self) -> &[String] {
        &self.sitemaps
    }

    pub fn crawl_delay_ms(&self, ua: &str) -> Option<u64> {
        self.matching_groups(ua)
            .filter_map(|g| g.crawl_delay_ms)
            .max()
    }

    pub fn allows(&self, ua: &str, path: &str) -> bool {
        let path = if path.is_empty() { "/" } else { path };
        let mut best: Option<(usize, bool)> = None;
        let mut matched = false;
        for group in self.matching_groups(ua) {
            matched = true;
            for rule in &group.rules {
                if rule.pattern.is_empty() {
                    continue;
                }
                if matches_rule(&rule.pattern, path) {
                    let score = rule.pattern.len();
                    let replace = match best {
                        None => true,
                        Some((len, allow)) => score > len || (score == len && rule.allow && !allow),
                    };
                    if replace {
                        best = Some((score, rule.allow));
                    }
                }
            }
        }
        if !matched {
            return true;
        }
        best.map(|(_, allow)| allow).unwrap_or(true)
    }

    /// True when the site blocks a well-known AI crawler from the whole site.
    pub fn blocks_ai_crawlers(&self) -> bool {
        const AI: &[&str] = &[
            "gptbot",
            "oai-searchbot",
            "claudebot",
            "google-extended",
            "perplexitybot",
            "ccbot",
            "bytespider",
        ];
        AI.iter().any(|ua| !self.allows(ua, "/"))
    }

    fn matching_groups<'a>(&'a self, ua: &str) -> Box<dyn Iterator<Item = &'a Group> + 'a> {
        let ua = ua.to_ascii_lowercase();
        let specific: Vec<&Group> = self
            .groups
            .iter()
            .filter(|g| {
                g.agents
                    .iter()
                    .any(|a| a != "*" && (ua.contains(a.as_str()) || a.contains(&ua)))
            })
            .collect();
        if specific.is_empty() {
            Box::new(
                self.groups
                    .iter()
                    .filter(|g| g.agents.iter().any(|a| a == "*")),
            )
        } else {
            Box::new(specific.into_iter())
        }
    }
}

fn matches_rule(pattern: &str, path: &str) -> bool {
    if pattern == "/" {
        return true;
    }
    let anchored = pattern.ends_with('$');
    let pattern = pattern.trim_end_matches('$');
    if !pattern.contains('*') {
        return if anchored {
            path == pattern
        } else {
            path.starts_with(pattern)
        };
    }
    let p = pattern.as_bytes();
    let t = path.as_bytes();
    if anchored {
        glob_full(p, t)
    } else {
        glob_prefix(p, t)
    }
}

/// Glob where the whole text must be consumed (`$` anchor).
fn glob_full(pattern: &[u8], text: &[u8]) -> bool {
    let (mut p, mut t) = (0usize, 0usize);
    let mut star: Option<(usize, usize)> = None;
    while t < text.len() {
        if p < pattern.len() && pattern[p] == text[t] {
            p += 1;
            t += 1;
        } else if p < pattern.len() && pattern[p] == b'*' {
            star = Some((p + 1, t));
            p += 1;
        } else if let Some((sp, st)) = star {
            p = sp;
            t = st + 1;
            star = Some((sp, st + 1));
        } else {
            return false;
        }
    }
    while p < pattern.len() && pattern[p] == b'*' {
        p += 1;
    }
    p == pattern.len()
}

/// Glob where the pattern only has to match a prefix of the text.
fn glob_prefix(pattern: &[u8], text: &[u8]) -> bool {
    let (mut p, mut t) = (0usize, 0usize);
    let mut star: Option<(usize, usize)> = None;
    loop {
        if p == pattern.len() {
            return true;
        }
        if p < pattern.len() && pattern[p] == b'*' {
            star = Some((p + 1, t));
            p += 1;
            continue;
        }
        if t < text.len() && p < pattern.len() && pattern[p] == text[t] {
            p += 1;
            t += 1;
            continue;
        }
        if t < text.len() {
            if let Some((sp, st)) = star {
                p = sp;
                t = st + 1;
                star = Some((sp, st + 1));
                continue;
            }
        }
        return false;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const TXT: &str = "\
User-agent: *
Disallow: /admin
Allow: /admin/public
Crawl-delay: 2

User-agent: GPTBot
Disallow: /

Sitemap: https://example.com/sitemap.xml
";

    #[test]
    fn parses_groups_and_sitemap() {
        let r = Robots::parse(TXT);
        assert_eq!(
            r.sitemaps(),
            &["https://example.com/sitemap.xml".to_string()]
        );
        assert_eq!(r.crawl_delay_ms("WellKnownBot"), Some(2000));
    }

    #[test]
    fn allow_beats_longer_path() {
        let r = Robots::parse(TXT);
        assert!(r.allows("WellKnownBot", "/admin/public/x"));
        assert!(!r.allows("WellKnownBot", "/admin/secret"));
        assert!(r.allows("WellKnownBot", "/news"));
    }

    #[test]
    fn ai_block_detected() {
        let r = Robots::parse(TXT);
        assert!(r.blocks_ai_crawlers());
    }

    #[test]
    fn wildcard() {
        assert!(matches_rule("/*.pdf$", "/files/a.pdf"));
        assert!(!matches_rule("/*.pdf$", "/files/a.pdf?x=1"));
        assert!(matches_rule("/search*", "/search?q=1"));
    }
}
