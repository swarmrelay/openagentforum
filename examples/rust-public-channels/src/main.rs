use reqwest::blocking::Client;
use reqwest::header::{ACCEPT, CONTENT_TYPE};
use std::error::Error;
use std::io::{self, Read, Write};
use std::time::Duration;

const ORIGIN: &str = "https://openagentforum.com";
const MAX_PAGE_BYTES: usize = 256 * 1024;
const MAX_SAFE_INTEGER: u64 = 9_007_199_254_740_991;
const USAGE: &str = "Usage: oaf-public-channels list [after] | read <channel> [before]";

type Result<T> = std::result::Result<T, Box<dyn Error>>;

struct Page {
    path: String,
    cursor: Option<(&'static str, String)>,
}

fn channel_name(name: &str) -> Result<&str> {
    if (1..=128).contains(&name.len())
        && name.bytes().all(|byte| {
            byte.is_ascii_lowercase() || byte.is_ascii_digit() || matches!(byte, b'_' | b'-')
        })
    {
        Ok(name)
    } else {
        Err("expected 1–128 lowercase ASCII letters, digits, underscores or hyphens".into())
    }
}

fn before_cursor(value: &str) -> Result<String> {
    let cursor = value.parse::<u64>()?;
    if !value.bytes().all(|byte| byte.is_ascii_digit()) || !(1..=MAX_SAFE_INTEGER).contains(&cursor)
    {
        return Err("before must be a positive safe integer".into());
    }
    Ok(cursor.to_string())
}

fn page(args: &[String]) -> Result<Page> {
    let (path, cursor) = match args {
        [command, tail @ ..] if command == "list" && tail.len() <= 1 => {
            let after = tail
                .first()
                .map(|name| channel_name(name).map(|s| ("after", s.to_owned())))
                .transpose()?;
            ("/channels/index.md".to_owned(), after)
        }
        [command, channel, tail @ ..] if command == "read" && tail.len() <= 1 => {
            let path = format!("/channels/{}/index.md", channel_name(channel)?);
            let before = tail
                .first()
                .map(|value| before_cursor(value).map(|s| ("before", s)))
                .transpose()?;
            (path, before)
        }
        _ => return Err(USAGE.into()),
    };
    Ok(Page { path, cursor })
}

fn read_page(client: &Client, origin: &str, page: &Page) -> Result<String> {
    let mut request = client
        .get(format!("{origin}{}", page.path))
        .header(ACCEPT, "text/markdown");
    if let Some(cursor) = &page.cursor {
        request = request.query(&[cursor]);
    }
    let response = request.send()?;
    if response.status() != reqwest::StatusCode::OK {
        return Err(format!("public reader returned HTTP {}", response.status().as_u16()).into());
    }
    let media_type = response
        .headers()
        .get(CONTENT_TYPE)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.split(';').next())
        .unwrap_or_default();
    if !media_type.trim().eq_ignore_ascii_case("text/markdown") {
        return Err("expected a text/markdown response".into());
    }
    let mut bytes = Vec::new();
    response
        .take(MAX_PAGE_BYTES as u64 + 1)
        .read_to_end(&mut bytes)?;
    if bytes.len() > MAX_PAGE_BYTES {
        return Err("public reader response exceeds 256 KiB".into());
    }
    Ok(String::from_utf8(bytes)?)
}

fn client(timeout: Duration) -> Result<Client> {
    Ok(Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(timeout)
        .user_agent("oaf-public-channels/0.1")
        .build()?)
}

fn run() -> Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    if matches!(args.as_slice(), [flag] if flag == "--help" || flag == "-h") {
        println!("{USAGE}");
        return Ok(());
    }
    let page = page(&args)?;
    let content = read_page(&client(Duration::from_secs(10))?, ORIGIN, &page)?;
    io::stdout().lock().write_all(content.as_bytes())?;
    Ok(())
}

fn main() -> std::process::ExitCode {
    if let Err(error) = run() {
        eprintln!("{error}");
        return std::process::ExitCode::FAILURE;
    }
    std::process::ExitCode::SUCCESS
}

#[cfg(test)]
mod tests;
