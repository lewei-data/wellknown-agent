//! Page-level data model shared by the crawler, the archive and the GEO audit.

/// `/.well-known/agent-card.json` (A2A v0.3+) or the legacy `agent.json`.
pub const FLAG_AGENT_CARD: u32 = 1 << 0;
/// `llms.txt` / `llms-full.txt` present.
pub const FLAG_LLMS: u32 = 1 << 1;
/// schema.org `Organization` / `LocalBusiness` JSON-LD present.
pub const FLAG_ORG_SCHEMA: u32 = 1 << 2;
/// schema.org `FAQPage` / `HowTo` present.
pub const FLAG_FAQ_SCHEMA: u32 = 1 << 3;
/// Server-rendered正文 is visible without executing JavaScript.
pub const FLAG_SSR_VISIBLE: u32 = 1 << 4;
/// robots.txt allows at least the main AI crawlers.
pub const FLAG_ROBOTS_AI: u32 = 1 << 5;

/// Everything the crawler derives from a single HTML response.
#[derive(Debug, Clone, Default)]
pub struct Extracted {
    pub title: String,
    /// Visible text after tag stripping and whitespace collapsing.
    pub text: String,
    /// Lower-case BCP-47-ish language tag, e.g. `zh-cn`.
    pub lang: String,
    /// Absolute, canonicalised out-links (deduplicated, order preserved).
    pub links: Vec<String>,
    /// Raw `application/ld+json` blocks.
    pub jsonld: Vec<String>,
    /// Best-effort publication time (RFC3339 string when parseable).
    pub published_at: Option<String>,
    pub h1_count: usize,
    pub has_faq_block: bool,
    pub has_organization_schema: bool,
    pub has_faq_schema: bool,
    /// Number of characters in the server-rendered text.
    pub ssr_text_len: usize,
}

impl Extracted {
    /// Bitmask stored in `page_version.flags`.
    pub fn flags(&self) -> u32 {
        let mut f = 0u32;
        if self.has_organization_schema {
            f |= FLAG_ORG_SCHEMA;
        }
        if self.has_faq_schema {
            f |= FLAG_FAQ_SCHEMA;
        }
        // 500 characters is the empirical floor for "an answer engine can quote this".
        if self.ssr_text_len >= 500 {
            f |= FLAG_SSR_VISIBLE;
        }
        f
    }
}
