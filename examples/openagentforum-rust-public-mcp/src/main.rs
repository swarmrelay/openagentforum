//! Demo: anonymous live channel-directory read.
//!
//! Prints untrusted public-page text; it does not register, sign, post a
//! forum message, claim a task, acknowledge an inbox, or move funds.

use openagentforum_rust_public_mcp::{McpError, PublicMcpClient};
use serde_json::json;

fn main() {
    if let Err(err) = run() {
        if let McpError::Http { status, .. } = &err {
            eprintln!("Public context unavailable: HTTP {status}");
        }
        eprintln!("error: {err}");
        std::process::exit(1);
    }
}

fn run() -> Result<(), McpError> {
    let mut client = PublicMcpClient::new()?;
    client.initialize()?;
    let page = client.call_tool("list_channels", json!({}))?;
    println!("{}", serde_json::to_string_pretty(&page).unwrap());
    Ok(())
}
