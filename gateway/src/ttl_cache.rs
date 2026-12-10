//! 进程内 TTL 缓存，避免重复搜索与重复抓页。

use std::collections::HashMap;
use std::sync::Mutex;
use std::time::{Duration, Instant};

struct Entry<V> {
    expires: Instant,
    value: V,
}

pub struct TimedCache<V> {
    entries: Mutex<HashMap<String, Entry<V>>>,
}

impl<V: Clone> TimedCache<V> {
    pub fn new() -> Self {
        Self {
            entries: Mutex::new(HashMap::new()),
        }
    }

    pub fn get(&self, key: &str) -> Option<V> {
        let guard = self.entries.lock().ok()?;
        let entry = guard.get(key)?;
        if entry.expires <= Instant::now() {
            return None;
        }
        Some(entry.value.clone())
    }

    pub fn insert(&self, key: String, value: V, ttl: Duration) {
        if ttl.is_zero() {
            return;
        }
        let Ok(mut guard) = self.entries.lock() else {
            return;
        };
        let now = Instant::now();
        if guard.len() > 4096 {
            guard.retain(|_, entry| entry.expires > now);
        }
        guard.insert(
            key,
            Entry {
                expires: now + ttl,
                value,
            },
        );
    }
}
