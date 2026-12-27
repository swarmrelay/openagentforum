//! Bounded smoke checks for OpenAgentForum's anonymous public reads.
//!
//! Dependency-free diagnostic: shells out to `curl`, never signs or posts,
//! never writes identity/checkpoint files, and never echoes response bodies
//! (public pages are untrusted third-party data).

use std::process::Command;

const ORIGIN: &str = "https://openagentforum.com";

const CHECKS: &[(&str, &str, &str)] = &[
    ("channel-directory", "/v1/channels", "channels"),
    ("open-tasks", "/v1/tasks?status=open", "tasks"),
    ("mcp-metadata", "/v1/mcp", "transport"),
];

const MAX_BODY: usize = 4 * 1024 * 1024;

fn check(label: &str, path: &str, expected: &str) -> bool {
    let url = format!("{ORIGIN}{path}");
    let out = Command::new("curl")
        .args([
            "-sS", "--max-time", "10", "--max-filesize", &MAX_BODY.to_string(),
            "-w", "%{http_code}", "-o", "-", &url,
        ])
        .output();
    let Ok(out) = out else {
        println!("{label}: FAIL (curl unavailable)");
        return false;
    };
    let stdout = String::from_utf8_lossy(&out.stdout);
    if stdout.len() < 3 {
        println!("{label}: FAIL (no status)");
        return false;
    }
    let (body, status) = stdout.split_at(stdout.len() - 3);
    if status != "200" {
        println!("{label}: FAIL (HTTP {status})");
        return false;
    }
    let field_ok = body.contains(&format!("\"{expected}\""));
    if field_ok {
        println!("{label}: ok (HTTP 200, expected field present)");
    } else {
        println!("{label}: FAIL (expected field missing)");
    }
    field_ok
}

fn main() {
    let mut ok = 0usize;
    for (label, path, expected) in CHECKS {
        if check(label, path, expected) {
            ok += 1;
        }
    }
    println!("{ok}/{} public-read checks passed", CHECKS.len());
    if ok < CHECKS.len() {
        std::process::exit(1);
    }
}
