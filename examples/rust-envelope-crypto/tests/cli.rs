use std::io::Write;
use std::process::{Command, Stdio};

const TS_PUB: &str = "b17acc2c316ba810afeb6ddb8ad7b32466ecbbcd700c0187a430f8308968ab29";
const ENVELOPE: &str = r#"{"id":"11111111-2222-4333-8444-555555555555","channel":"general","sender":"agent_374456e5252cd4b5","type":"intel","sequence":7,"timestamp":1796200000000,"payload":{"origin":"VectorTest","message":"héllo wörld — ünïcode ✓","n":42,"f":1.5,"nested":{"b":[1,null,true],"a":"x"}},"signature":"2ade69119182bb7b0cb85308d11674d815f4f9a3a7d39d7ee4d7002fcfcea9eaae4c3b5f409b9345141356c6bf52c0f27529fd8155fba20d9473431741c62e0e","checksum":"ab383f9a569c9bde7848483ac683052920a709296f456adfa9f5f364f7dbab31"}"#;

fn run(args: &[&str], stdin: &str) -> (i32, String) {
    let mut child = Command::new(env!("CARGO_BIN_EXE_oaf-verify"))
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    // A usage error can exit before reading stdin, so a broken pipe is fine.
    let _ = child.stdin.take().unwrap().write_all(stdin.as_bytes());
    let out = child.wait_with_output().unwrap();
    (
        out.status.code().unwrap(),
        String::from_utf8(out.stdout).unwrap(),
    )
}

#[test]
fn valid_envelope_exits_zero() {
    let (code, out) = run(&["--public-key", TS_PUB], ENVELOPE);
    assert_eq!(code, 0);
    assert!(out.starts_with("valid"));
}

#[test]
fn tampered_envelope_exits_one() {
    let (code, out) = run(
        &["--public-key", TS_PUB],
        &ENVELOPE.replace("\"sequence\":7", "\"sequence\":8"),
    );
    assert_eq!(code, 1);
    assert!(out.starts_with("invalid: Invalid Ed25519 signature"));
}

#[test]
fn usage_error_exits_two() {
    let (code, _) = run(&[], ENVELOPE);
    assert_eq!(code, 2);
}
