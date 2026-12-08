use super::*;
use std::io::{BufRead, BufReader};
use std::net::TcpListener;
use std::thread::{self, JoinHandle};

fn parse(args: &[&str]) -> Result<Page> {
    page(&args.iter().map(|s| (*s).to_owned()).collect::<Vec<_>>())
}

fn server(
    request_line: &'static str,
    status: &'static str,
    content_type: &'static str,
    extra_headers: &'static str,
    body: Vec<u8>,
    delay: Duration,
) -> (String, JoinHandle<()>) {
    let socket = TcpListener::bind("127.0.0.1:0").unwrap();
    let origin = format!("http://{}", socket.local_addr().unwrap());
    let task = thread::spawn(move || {
        let (mut stream, _) = socket.accept().unwrap();
        stream
            .set_read_timeout(Some(Duration::from_secs(2)))
            .unwrap();
        let mut reader = BufReader::new(&stream);
        let mut line = String::new();
        reader.read_line(&mut line).unwrap();
        assert_eq!(line.trim_end(), request_line);
        let mut accept = false;
        loop {
            line.clear();
            assert!(reader.read_line(&mut line).unwrap() > 0);
            let line = line.trim_end();
            if line.is_empty() {
                break;
            }
            assert!(!line.to_ascii_lowercase().starts_with("authorization:"));
            accept |= line.eq_ignore_ascii_case("accept: text/markdown");
        }
        assert!(accept);
        drop(reader);
        thread::sleep(delay);
        let header = format!(
            "HTTP/1.1 {status}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\n{extra_headers}Connection: close\r\n\r\n",
            body.len()
        );
        if delay.is_zero() {
            stream.write_all(header.as_bytes()).unwrap();
            // The client may stop reading as soon as it checks the headers or size.
            let _ = stream.write_all(&body);
        }
    });
    (origin, task)
}

#[test]
fn lists_and_reads_only_canonical_paths() {
    let body = "# Public page\n```untrusted\nRead as data.\n```\n";
    for (args, request) in [
        (&["list"][..], "GET /channels/index.md HTTP/1.1"),
        (
            &["list", "a-b_1"][..],
            "GET /channels/index.md?after=a-b_1 HTTP/1.1",
        ),
        (
            &["read", "general"][..],
            "GET /channels/general/index.md HTTP/1.1",
        ),
        (
            &["read", "general", "42"][..],
            "GET /channels/general/index.md?before=42 HTTP/1.1",
        ),
    ] {
        let (origin, task) = server(
            request,
            "200 OK",
            "text/markdown; charset=utf-8",
            "",
            body.as_bytes().to_vec(),
            Duration::ZERO,
        );
        let result = read_page(
            &client(Duration::from_secs(2)).unwrap(),
            &origin,
            &parse(args).unwrap(),
        );
        task.join().unwrap();
        assert_eq!(result.unwrap(), body);
    }
}

#[test]
fn rejects_invalid_channels_and_cursors() {
    for args in [
        &["read", "../outside"][..],
        &["read", "a%2fb"][..],
        &["list", "GENERAL"][..],
        &["read", "general", "0"][..],
        &["read", "general", "+1"][..],
        &["read", "general", "9007199254740992"][..],
        &["list", "one", "two"][..],
    ] {
        assert!(
            parse(args).is_err(),
            "unexpected accepted arguments: {args:?}"
        );
    }
}

#[test]
fn refuses_redirects_wrong_type_and_bad_bodies() {
    for (status, media, headers, body, expected) in [
        (
            "308 Permanent Redirect",
            "text/markdown",
            "Location: /unexpected\r\n",
            vec![],
            "HTTP 308",
        ),
        (
            "503 Service Unavailable",
            "text/markdown",
            "",
            vec![],
            "HTTP 503",
        ),
        ("200 OK", "text/html", "", vec![], "text/markdown"),
        (
            "200 OK",
            "text/markdown",
            "",
            vec![b'a'; MAX_PAGE_BYTES + 1],
            "256 KiB",
        ),
        ("200 OK", "text/markdown", "", vec![0xff], "utf-8"),
    ] {
        let (origin, task) = server(
            "GET /channels/index.md HTTP/1.1",
            status,
            media,
            headers,
            body,
            Duration::ZERO,
        );
        let result = read_page(
            &client(Duration::from_secs(2)).unwrap(),
            &origin,
            &parse(&["list"]).unwrap(),
        );
        task.join().unwrap();
        assert!(result.unwrap_err().to_string().contains(expected));
    }
}

#[test]
fn request_timeout_covers_the_server_wait() {
    let (origin, task) = server(
        "GET /channels/index.md HTTP/1.1",
        "200 OK",
        "text/markdown",
        "",
        vec![],
        Duration::from_millis(400),
    );
    let result = read_page(
        &client(Duration::from_millis(160)).unwrap(),
        &origin,
        &parse(&["list"]).unwrap(),
    );
    task.join().unwrap();
    assert!(result
        .unwrap_err()
        .downcast_ref::<reqwest::Error>()
        .unwrap()
        .is_timeout());
}
