//! Shared primitives for WellKnownBot: URL canonicalisation, extraction,
//! authority ranking, robots parsing, SimHash and time helpers.
//!
//! The extraction/ranking code is intentionally close to the gateway's
//! `page.rs` / `rank.rs` so that both sides agree on what a page "is".

pub mod extract;
pub mod model;
pub mod rank;
pub mod robots;
pub mod simhash;
pub mod timeutil;
pub mod url_canon;

pub use model::{Extracted, FLAG_AGENT_CARD, FLAG_FAQ_SCHEMA, FLAG_LLMS, FLAG_ORG_SCHEMA};
pub use model::{FLAG_ROBOTS_AI, FLAG_SSR_VISIBLE};
