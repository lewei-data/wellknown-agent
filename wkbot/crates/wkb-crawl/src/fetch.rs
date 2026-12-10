//! Fetch layer: one blocking HTTP client per worker thread.
//!
//! ureq keeps the dependency surface small and matches the gateway's existing
//! snapshot path; the async rewrite can happen once render concurrency matters.

use std::io::Read;
use std::time::{Duration, Instant};

use thiserror::Error;

#[derive(Debug, Clone)]
pub struct FetchConfig {
    pub timeout_ms: u64,
    pub max_bytes: usize,
    pub user_agent: String,
    pub proxy: Option<String>,
}

impl Default for FetchConfig {
    fn default() -> Self {
        Self {
            timeout_ms: 15_000,
            max_bytes: 2 * 1024 * 1024,
            user_agent: format!(
                "WellKnownBot/1.0 (+https://ai.boraydata.com/agent/bot; bot@boraydata.com)"
            ),
            proxy: None,
        }
    }
}

#[derive(Debug, Error)]
pub enum FetchError {
    #[error("network error: {0}")]
    Network(String),
    #[error("unsupported content type: {0}")]
    Unsupported(String),
    #[error("io error: {0}")]
    Io(String),
}

#[derive(Debug, Clone)]
pub struct Fetched {
    pub url: String,
    pub final_url: String,
    pub status: u16,
    pub content_type: String,
    pub body: Vec<u8>,
    pub elapsed_ms: u64,
}

pub struct Fetcher {
    agent: ureq::Agent,
    max_bytes: usize,
}

impl Fetcher {
    pub fn new(cfg: &FetchConfig) -> Result<Self, FetchError> {
        let mut builder = ureq::AgentBuilder::new()
            .timeout(Duration::from_millis(cfg.timeout_ms))
            .redirects(5)
            .user_agent(&cfg.user_agent);
        if let Some(proxy) = &cfg.proxy {
            let p = ureq::Proxy::new(proxy.as_str())
                .map_err(|e| FetchError::Network(format!("proxy: {e}")))?;
            builder = builder.proxy(p);
        }
        Ok(Self {
            agent: builder.build(),
            max_bytes: cfg.max_bytes,
        })
    }

    pub fn fetch(&self, url: &str) -> Result<Fetched, FetchError> {
        let started = Instant::now();
        let resp = match self.agent.get(url).call() {
            Ok(r) => r,
            // 4xx/5xx still carry a body worth archiving and scoring.
            Err(ureq::Error::Status(_, r)) => r,
            Err(e) => return Err(FetchError::Network(e.to_string())),
        };

        let status = resp.status();
        let content_type = resp
            .header("content-type")
            .unwrap_or("")
            .split(';')
            .next()
            .unwrap_or("")
            .trim()
            .to_ascii_lowercase();
        let final_url = resp.get_url().to_string();

        if !is_supported(&content_type) {
            return Err(FetchError::Unsupported(content_type));
        }

        let mut body = Vec::new();
        resp.into_reader()
            .take(self.max_bytes as u64)
            .read_to_end(&mut body)
            .map_err(|e| FetchError::Io(e.to_string()))?;

        Ok(Fetched {
            url: url.to_string(),
            final_url,
            status,
            content_type,
            body,
            elapsed_ms: started.elapsed().as_millis() as u64,
        })
    }

    /// Fetch robots.txt; an empty or failed response yields `None` (allow all).
    pub fn fetch_text(&self, url: &str) -> Option<String> {
        let resp = self.agent.get(url).call().ok()?;
        if resp.status() >= 400 {
            return None;
        }
        let mut body = String::new();
        resp.into_reader()
            .take(512 * 1024)
            .read_to_string(&mut body)
            .ok()?;
        Some(body)
    }
}

fn is_supported(content_type: &str) -> bool {
    matches!(
        content_type,
        "" | "text/html"
            | "application/xhtml+xml"
            | "text/plain"
            | "application/json"
            | "application/xml"
            | "text/xml"
            | "text/robots"
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn content_type_gate() {
        assert!(is_supported("text/html"));
        assert!(is_supported("application/xhtml+xml"));
        assert!(!is_supported("image/png"));
        assert!(!is_supported("application/pdf"));
    }
}
