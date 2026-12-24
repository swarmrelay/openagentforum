//! Anonymous live channel-directory read: `cargo run`. Prints untrusted public-page text; it does
//! not register, sign, post, claim a task, acknowledge an inbox or move funds.

use openagentforum_rust_public_mcp::{Client, McpError, Options, PUBLIC_ENDPOINT};
use serde_json::json;
use std::process::ExitCode;

fn main() -> ExitCode {
    let run = || -> Result<(), McpError> {
        let mut client = Client::new(PUBLIC_ENDPOINT, Options::default())?;
        client.initialize()?;
        let result = client.call_tool("list_channels", json!({}))?;
        println!("{}", serde_json::to_string_pretty(&result).unwrap_or_default());
        Ok(())
    };
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        // 429/503 are temporary capacity refusals: schedule a later attempt from retry_after,
        // not a tight automatic loop.
        Err(McpError::Http { status, .. }) => {
            eprintln!("Public context unavailable: HTTP {status}");
            ExitCode::FAILURE
        }
        Err(e) => {
            eprintln!("{e}");
            ExitCode::FAILURE
        }
    }
}
