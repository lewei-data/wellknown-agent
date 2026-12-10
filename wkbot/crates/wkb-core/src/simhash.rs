//! 64-bit SimHash for near-duplicate detection.
//!
//! Same document syndicated across hundreds of sites should be archived once and
//! referenced afterwards; SimHash with Hamming <= 3 is the cheap first pass.

use sha2::{Digest, Sha256};

pub fn simhash64(text: &str) -> u64 {
    if text.is_empty() {
        return 0;
    }
    let mut acc = [0i32; 64];
    for token in tokens(text) {
        let h = hash_token(&token);
        for (i, slot) in acc.iter_mut().enumerate() {
            if (h >> i) & 1 == 1 {
                *slot += 1;
            } else {
                *slot -= 1;
            }
        }
    }
    let mut out = 0u64;
    for (i, slot) in acc.iter().enumerate() {
        if *slot > 0 {
            out |= 1u64 << i;
        }
    }
    out
}

pub fn hamming(a: u64, b: u64) -> u32 {
    (a ^ b).count_ones()
}

pub fn is_near_duplicate(a: u64, b: u64) -> bool {
    a != 0 && b != 0 && hamming(a, b) <= 3
}

fn hash_token(token: &str) -> u64 {
    let mut h = Sha256::new();
    h.update(token.as_bytes());
    let d = h.finalize();
    u64::from_be_bytes([d[0], d[1], d[2], d[3], d[4], d[5], d[6], d[7]])
}

fn tokens(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut word = String::new();
    for ch in text.chars() {
        if is_cjk(ch) {
            if !word.is_empty() {
                push_word(&mut out, &mut word);
            }
            out.push(ch.to_string());
        } else if ch.is_alphanumeric() {
            word.push(ch.to_ascii_lowercase());
        } else if !word.is_empty() {
            push_word(&mut out, &mut word);
        }
        if out.len() > 200_000 {
            break;
        }
    }
    if !word.is_empty() {
        push_word(&mut out, &mut word);
    }
    out
}

fn push_word(out: &mut Vec<String>, word: &mut String) {
    if word.chars().count() >= 2 {
        out.push(std::mem::take(word));
    } else {
        word.clear();
    }
}

fn is_cjk(ch: char) -> bool {
    matches!(ch as u32,
        0x3040..=0x30ff | 0x3400..=0x4dbf | 0x4e00..=0x9fff | 0xf900..=0xfaff)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn near_duplicates_are_close() {
        let a = "柏睿数据发布实时分析数据库新版本，支持流式计算与向量检索。";
        let b = "柏睿数据发布实时分析数据库新版本，支持流式计算与向量检索！";
        assert!(hamming(simhash64(a), simhash64(b)) <= 3);
    }

    #[test]
    fn different_texts_are_far() {
        let a = "柏睿数据发布实时分析数据库新版本。";
        let b = "今天北京天气晴朗，适合去颐和园散步。";
        assert!(hamming(simhash64(a), simhash64(b)) > 10);
    }

    #[test]
    fn empty_is_zero() {
        assert_eq!(simhash64(""), 0);
    }
}
