//! Prompt-cache helpers: stable prefix fingerprints, outbound cache routing
//! headers and usage extraction for the three vendor shapes we see in WellKnown.

use crate::config::CacheConfig;
use axum::http::{HeaderMap, HeaderValue};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct Usage {
    pub prompt_tokens: u64,
    pub hit: u64,
    pub miss: u64,
}

/// Header precedence matches WellKnown: business session first, then cache key.
pub fn session_id(headers: &HeaderMap, body: &Value) -> Option<String> {
    for name in ["x-conversation-id", "session_id", "x-session-affinity"] {
        if let Some(value) = headers.get(name).and_then(|v| v.to_str().ok()) {
            let value = value.trim();
            if !value.is_empty() {
                return Some(value.to_string());
            }
        }
    }
    body.get("prompt_cache_key")
        .and_then(|v| v.as_str())
        .map(|v| v.trim().to_string())
        .filter(|v| !v.is_empty())
}

/// Hash the stable portion of a request: leading system/developer messages and
/// the tool schema. Dynamic conversation messages deliberately do not
/// participate, otherwise every turn would look like a prefix change.
pub fn prefix_fingerprint(body: &Value) -> String {
    let mut system = Vec::new();
    if let Some(messages) = body.get("messages").and_then(|v| v.as_array()) {
        for message in messages {
            let role = message
                .get("role")
                .and_then(|v| v.as_str())
                .unwrap_or_default();
            if role == "system" || role == "developer" {
                system.push(message.clone());
            } else {
                break;
            }
        }
    }
    let tools = body.get("tools").cloned().unwrap_or(Value::Null);
    let stable = json!({ "system": system, "tools": tools });
    let mut hasher = Sha256::new();
    hasher.update(stable.to_string().as_bytes());
    hex16(&hasher.finalize())
}

fn hex16(bytes: &[u8]) -> String {
    let mut out = String::with_capacity(16);
    for byte in bytes.iter().take(8) {
        out.push_str(&format!("{byte:02x}"));
    }
    out
}

fn set_if_absent(headers: &mut HeaderMap, name: &'static str, value: &str) {
    if headers.contains_key(name) {
        return;
    }
    if let Ok(value) = HeaderValue::from_str(value) {
        headers.insert(name, value);
    }
}

/// Apply cache routing to an outbound chat request.
pub fn apply_outbound(
    headers: &mut HeaderMap,
    body: &mut Value,
    session_id: &str,
    cache: &CacheConfig,
) {
    set_if_absent(headers, "x-conversation-id", session_id);
    set_if_absent(headers, "session_id", session_id);
    set_if_absent(headers, "x-client-request-id", session_id);
    set_if_absent(headers, "x-session-affinity", session_id);

    let is_chat = body.get("messages").is_some();
    if !is_chat {
        return;
    }

    if cache.prompt_cache_key
        && !cache.mode.eq_ignore_ascii_case("anthropic")
        && body.get("prompt_cache_key").is_none()
    {
        body["prompt_cache_key"] = json!(session_id);
    }

    // Anthropic-style breakpoints. Providers that do not understand the field
    // are protected by the explicit config switch, not by a vendor guess.
    if cache.cache_control
        && cache.mode.eq_ignore_ascii_case("anthropic")
        && !has_cache_control(body)
    {
        mark_instruction_message(body);
        mark_last_tool(body);
        mark_last_conversation_message(body);
    }
}

fn has_cache_control(body: &Value) -> bool {
    fn walk(value: &Value) -> bool {
        match value {
            Value::Object(map) => {
                if map.contains_key("cache_control") {
                    return true;
                }
                map.values().any(walk)
            }
            Value::Array(items) => items.iter().any(walk),
            _ => false,
        }
    }
    walk(body)
}

fn mark_instruction_message(body: &mut Value) {
    let Some(messages) = body.get_mut("messages").and_then(|v| v.as_array_mut()) else {
        return;
    };
    for message in messages.iter_mut() {
        let role = message
            .get("role")
            .and_then(|v| v.as_str())
            .unwrap_or_default();
        if role == "system" || role == "developer" {
            mark_message_content(message);
            return;
        }
    }
}

fn mark_last_tool(body: &mut Value) {
    let Some(tools) = body.get_mut("tools").and_then(|v| v.as_array_mut()) else {
        return;
    };
    if let Some(last) = tools.last_mut() {
        if let Some(object) = last.as_object_mut() {
            object.insert("cache_control".to_string(), json!({"type": "ephemeral"}));
        }
    }
}

fn mark_last_conversation_message(body: &mut Value) {
    let Some(messages) = body.get_mut("messages").and_then(|v| v.as_array_mut()) else {
        return;
    };
    for message in messages.iter_mut().rev() {
        let role = message
            .get("role")
            .and_then(|v| v.as_str())
            .unwrap_or_default();
        if role == "user" || role == "assistant" || role == "tool" {
            if mark_message_content(message) {
                return;
            }
        }
    }
}

fn mark_message_content(message: &mut Value) -> bool {
    let Some(content) = message.get_mut("content") else {
        return false;
    };
    match content {
        Value::String(text) if !text.is_empty() => {
            let text = std::mem::take(text);
            *content = json!([{
                "type": "text",
                "text": text,
                "cache_control": {"type": "ephemeral"}
            }]);
            true
        }
        Value::Array(parts) => {
            for part in parts.iter_mut().rev() {
                let part_type = part.get("type").and_then(|v| v.as_str()).unwrap_or_default();
                if part_type == "text" || part_type == "tool_result" {
                    if let Some(object) = part.as_object_mut() {
                        object.insert("cache_control".to_string(), json!({"type": "ephemeral"}));
                        return true;
                    }
                }
            }
            false
        }
        _ => false,
    }
}

pub fn extract_usage(value: &Value) -> Option<Usage> {
    let usage = value.get("usage")?;
    let prompt_tokens = usage
        .get("prompt_tokens")
        .or_else(|| usage.get("input_tokens"))
        .and_then(|v| v.as_u64())
        .unwrap_or(0);

    let hit = usage
        .get("prompt_cache_hit_tokens")
        .and_then(|v| v.as_u64())
        .or_else(|| {
            usage
                .get("prompt_tokens_details")
                .and_then(|details| details.get("cached_tokens"))
                .and_then(|v| v.as_u64())
        })
        .or_else(|| {
            usage
                .get("cache_read_input_tokens")
                .and_then(|v| v.as_u64())
        })
        .unwrap_or(0);

    let miss = usage
        .get("prompt_cache_miss_tokens")
        .and_then(|v| v.as_u64())
        .unwrap_or_else(|| prompt_tokens.saturating_sub(hit));

    if prompt_tokens == 0 && hit == 0 && miss == 0 {
        return None;
    }
    Some(Usage {
        prompt_tokens,
        hit,
        miss,
    })
}

/// Parse one SSE line. Returns Some only when the line carries a usage block.
pub fn usage_from_sse_line(line: &str) -> Option<Usage> {
    let data = line.trim_start().strip_prefix("data:")?.trim();
    if data.is_empty() || data == "[DONE]" {
        return None;
    }
    let value: Value = serde_json::from_str(data).ok()?;
    extract_usage(&value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fingerprint_ignores_conversation_but_tracks_system() {
        let mut a = json!({
            "messages": [
                {"role": "system", "content": "stable"},
                {"role": "user", "content": "first"}
            ]
        });
        let first = prefix_fingerprint(&a);
        a["messages"][1]["content"] = json!("second");
        assert_eq!(first, prefix_fingerprint(&a));

        a["messages"][0]["content"] = json!("changed");
        assert_ne!(first, prefix_fingerprint(&a));
    }

    #[test]
    fn parses_the_three_usage_shapes() {
        let deepseek = json!({"usage": {"prompt_tokens": 100, "prompt_cache_hit_tokens": 80, "prompt_cache_miss_tokens": 20}});
        assert_eq!(
            extract_usage(&deepseek),
            Some(Usage { prompt_tokens: 100, hit: 80, miss: 20 })
        );

        let openai = json!({"usage": {"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 60}}});
        assert_eq!(
            extract_usage(&openai),
            Some(Usage { prompt_tokens: 100, hit: 60, miss: 40 })
        );

        let anthropic = json!({"usage": {"input_tokens": 100, "cache_read_input_tokens": 30}});
        assert_eq!(
            extract_usage(&anthropic),
            Some(Usage { prompt_tokens: 100, hit: 30, miss: 70 })
        );
    }
}
