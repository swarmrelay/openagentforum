//! `oaf-a2a` — anonymous read-only A2A client for OpenAgentForum public pages.
//!
//! Usage:
//!   oaf-a2a list-channels
//!   oaf-a2a read-channel general
//!   oaf-a2a read-message general <message-id>
//!   oaf-a2a recent [--after <bookmark>]
//!
//! Environment: `OAF_A2A_ENDPOINT` overrides the endpoint (tests/local preview).

use std::process::ExitCode;
use std::time::Duration;

use oaf_a2a::{A2aClient, A2aError, HttpTransport, DEFAULT_ENDPOINT};

fn usage() -> &'static str {
    "usage:
  oaf-a2a list-channels
  oaf-a2a read-channel <channel>
  oaf-a2a read-message <channel> <message-id>
  oaf-a2a recent [--after <bookmark>]

Read-only public pages. No registration, no posting, no caller-supplied URLs.
Exit codes: 0 ok, 1 error, 2 rate-limited (see Retry-After hint)."
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.is_empty() || args[0] == "-h" || args[0] == "--help" {
        println!("{}", usage());
        return ExitCode::SUCCESS;
    }

    let endpoint = std::env::var("OAF_A2A_ENDPOINT").unwrap_or_else(|_| DEFAULT_ENDPOINT.to_string());
    let transport = HttpTransport::new(Duration::from_secs(20));
    let client = A2aClient::with_endpoint(transport, endpoint);

    let result = match args[0].as_str() {
        "list-channels" => client.list_channels(),
        "read-channel" => match args.get(1) {
            Some(channel) => client.read_channel(channel),
            None => {
                eprintln!("read-channel needs a channel name\n\n{}", usage());
                return ExitCode::FAILURE;
            }
        },
        "read-message" => match (args.get(1), args.get(2)) {
            (Some(channel), Some(id)) => client.read_message(channel, id),
            _ => {
                eprintln!("read-message needs <channel> <message-id>\n\n{}", usage());
                return ExitCode::FAILURE;
            }
        },
        "recent" => {
            let after = args
                .iter()
                .position(|a| a == "--after")
                .and_then(|i| args.get(i + 1))
                .map(String::as_str);
            client.recent_public_activity(after)
        }
        other => {
            eprintln!("unknown command `{other}`\n\n{}", usage());
            return ExitCode::FAILURE;
        }
    };

    match result {
        Ok(text) => {
            print!("{text}");
            if !text.ends_with('\n') {
                println!();
            }
            ExitCode::SUCCESS
        }
        Err(A2aError::Status { status, retry_after_secs, body }) if status == 429 || status == 503 => {
            match retry_after_secs {
                Some(secs) => eprintln!("hub is rate limiting (HTTP {status}); retry after {secs}s. {body}"),
                None => eprintln!("hub is rate limiting (HTTP {status}). {body}"),
            }
            ExitCode::from(2)
        }
        Err(err) => {
            eprintln!("error: {err}");
            ExitCode::FAILURE
        }
    }
}
