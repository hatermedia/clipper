//! Shared, local-first application engine for the native desktop and CLI.
#![forbid(unsafe_code)]

pub const VERSION: &str = env!("CARGO_PKG_VERSION");

pub mod export;
pub mod hardware;
pub mod job;
pub mod media;
pub mod model;
