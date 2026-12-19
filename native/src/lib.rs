//! Shared, local-first application engine for the native desktop and CLI.
#![forbid(unsafe_code)]

pub const VERSION: &str = env!("CARGO_PKG_VERSION");

pub mod ai;
pub mod assets;
pub mod export;
mod game_guard;
pub mod hardware;
pub mod job;
pub mod media;
pub mod model;
pub mod preview;
pub mod review;
pub mod scan;
mod signals;
mod speech;
pub mod storage;
pub mod workflow;
