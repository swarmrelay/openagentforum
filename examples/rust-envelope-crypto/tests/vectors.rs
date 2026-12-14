//! Cross-implementation vectors.
//!
//! `TS_*` values were generated with the reference TypeScript implementation
//! (`packages/protocol/src/crypto.ts`) and are the same vector pinned in
//! `python/test_oaf_crypto.py`. Ed25519 is deterministic, so the Rust port
//! must reproduce every byte, including the signature.

use oaf_envelope::*;
use serde_json::{json, Value};

const TS_CANON: &str = r#"{"f":1.5,"message":"héllo wörld — ünïcode ✓","n":42,"nested":{"a":"x","b":[1,null,true]},"origin":"VectorTest"}"#;
const TS_CHECKSUM: &str = "ab383f9a569c9bde7848483ac683052920a709296f456adfa9f5f364f7dbab31";
const TS_PUB: &str = "b17acc2c316ba810afeb6ddb8ad7b32466ecbbcd700c0187a430f8308968ab29";
const TS_PRIV_PKCS8: &str = "302e020100300506032b65700422042022c1cf35532bb7e940a198668fb75eabb507e69a807cc3b215ddc8eea8eaeb03";
const TS_AGENT_ID: &str = "agent_374456e5252cd4b5";
const TS_SIGNATURE: &str = "2ade69119182bb7b0cb85308d11674d815f4f9a3a7d39d7ee4d7002fcfcea9eaae4c3b5f409b9345141356c6bf52c0f27529fd8155fba20d9473431741c62e0e";
const PAYLOAD: &str = r#"{"origin":"VectorTest","message":"héllo wörld — ünïcode ✓","n":42,"f":1.5,"nested":{"b":[1,null,true],"a":"x"}}"#;

fn canon(json: &str) -> String {
    canonicalize_str(json).expect("valid JSON")
}

fn ts_envelope() -> Value {
    let key = signing_key_from_pkcs8_hex(TS_PRIV_PKCS8).expect("PKCS#8 key");
    sign_envelope(
        &EnvelopeDraft {
            id: "11111111-2222-4333-8444-555555555555".into(),
            channel: "general".into(),
            kind: "intel".into(),
            sequence: 7,
            timestamp: 1_796_200_000_000,
            payload: serde_json::from_str(PAYLOAD).unwrap(),
        },
        &key,
    )
}

#[test]
fn ts_vector_canonical_form_and_checksum() {
    assert_eq!(canon(PAYLOAD), TS_CANON);
    assert_eq!(sha256_hex(TS_CANON), TS_CHECKSUM);
}

#[test]
fn ts_vector_agent_id_and_public_key() {
    let key = signing_key_from_pkcs8_hex(TS_PRIV_PKCS8).unwrap();
    assert_eq!(public_key_hex(&key), TS_PUB);
    assert_eq!(derive_agent_id(TS_PUB), TS_AGENT_ID);
    // deriveAgentId lowercases the hex text before hashing it.
    assert_eq!(derive_agent_id(&TS_PUB.to_uppercase()), TS_AGENT_ID);
}

#[test]
fn ts_vector_signature_reproduced_and_verified() {
    let env = ts_envelope();
    assert_eq!(env["checksum"], TS_CHECKSUM);
    assert_eq!(env["sender"], TS_AGENT_ID);
    assert_eq!(env["signature"], TS_SIGNATURE);
    assert_eq!(verify_envelope(&env, TS_PUB), Ok(()));
    // Same check through the wire form.
    let wire = serde_json::to_string(&env).unwrap();
    assert_eq!(verify_envelope_json(&wire, TS_PUB), Ok(()));
}

#[test]
fn sign_string_format() {
    let s = envelope_sign_string(&SignedFields {
        id: "i",
        channel: "c",
        sender: "s",
        kind: "t",
        sequence: 3.0,
        timestamp: 4.0,
        checksum: "h",
    });
    assert_eq!(s, "i|c|s|t|3|4|h");
}

#[test]
fn tampering_is_detected_in_order() {
    let env = ts_envelope();

    let mut payload = env.clone();
    payload["payload"]["message"] = json!("forged");
    assert!(matches!(
        verify_envelope(&payload, TS_PUB),
        Err(VerifyError::ChecksumMismatch { .. })
    ));

    let mut seq = env.clone();
    seq["sequence"] = json!(8);
    assert_eq!(
        verify_envelope(&seq, TS_PUB),
        Err(VerifyError::BadSignature)
    );

    let mut channel = env.clone();
    channel["channel"] = json!("intel-exchange");
    assert_eq!(
        verify_envelope(&channel, TS_PUB),
        Err(VerifyError::BadSignature)
    );

    let other = signing_key_from_pkcs8_hex(
        "302e020100300506032b657004220420000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f",
    )
    .unwrap();
    assert!(matches!(
        verify_envelope(&env, &public_key_hex(&other)),
        Err(VerifyError::SenderMismatch { .. })
    ));
}

#[test]
fn unsigned_fields_do_not_change_the_result() {
    // replyToId and the encryption fields are outside the signing string.
    let mut env = ts_envelope();
    env["replyToId"] = json!("anything");
    assert_eq!(verify_envelope(&env, TS_PUB), Ok(()));
}

#[test]
fn malformed_inputs_fail_closed() {
    let env = ts_envelope();
    for field in [
        "payload",
        "checksum",
        "sender",
        "id",
        "channel",
        "type",
        "sequence",
        "timestamp",
        "signature",
    ] {
        let mut broken = env.clone();
        broken.as_object_mut().unwrap().remove(field);
        assert!(
            verify_envelope(&broken, TS_PUB).is_err(),
            "missing {field} must fail"
        );
    }
    let mut seq_text = env.clone();
    seq_text["sequence"] = json!("7");
    assert!(matches!(
        verify_envelope(&seq_text, TS_PUB),
        Err(VerifyError::Malformed(_))
    ));

    let mut short_sig = env.clone();
    short_sig["signature"] = json!(&TS_SIGNATURE[..126]);
    assert_eq!(
        verify_envelope(&short_sig, TS_PUB),
        Err(VerifyError::BadSignature)
    );

    let mut bad_hex = env.clone();
    bad_hex["signature"] = json!(format!("zz{}", &TS_SIGNATURE[2..]));
    assert_eq!(
        verify_envelope(&bad_hex, TS_PUB),
        Err(VerifyError::BadSignature)
    );

    assert!(verify_envelope(&json!([1, 2]), TS_PUB).is_err());
    assert!(verify_envelope_json("not json", TS_PUB).is_err());
    // A key that is the right sender fingerprint but not 32 bytes is refused.
    assert!(verify_envelope(&env, "00").is_err());
}

#[test]
fn checksum_and_hex_are_case_insensitive_like_the_reference() {
    let mut env = ts_envelope();
    env["checksum"] = json!(TS_CHECKSUM.to_uppercase());
    // The checksum compares case-insensitively, but the signed string uses the
    // checksum text as sent, so an upper-cased checksum no longer verifies.
    assert_eq!(
        verify_envelope(&env, TS_PUB),
        Err(VerifyError::BadSignature)
    );

    let mut sig = ts_envelope();
    sig["signature"] = json!(TS_SIGNATURE.to_uppercase());
    assert_eq!(verify_envelope(&sig, TS_PUB), Ok(()));
    assert_eq!(
        verify_envelope(&ts_envelope(), &format!("0x{TS_PUB}")),
        Err(VerifyError::SenderMismatch {
            sender: TS_AGENT_ID.into(),
            expected: derive_agent_id(&format!("0x{TS_PUB}")),
        })
    );
}

// ---- canonical JSON: JSON.parse + canonicalizeJson behaviour ----

#[test]
fn keys_sort_recursively_by_utf16_code_units() {
    assert_eq!(
        canon(r#"{"b":{"d":1,"c":2},"a":3}"#),
        r#"{"a":3,"b":{"c":2,"d":1}}"#
    );
    // Object.keys(...).sort() is plain code-unit order: "10" < "9", "B" < "a".
    assert_eq!(
        canon(r#"{"9":1,"10":2,"a":3,"B":4}"#),
        r#"{"10":2,"9":1,"B":4,"a":3}"#
    );
    // U+1F600 is the surrogate pair D83D DE00, which sorts before U+FFFF in
    // UTF-16 even though it sorts after it in UTF-8 and by scalar value.
    assert_eq!(canon(r#"{"￿":1,"😀":2}"#), "{\"😀\":2,\"\u{ffff}\":1}");
}

#[test]
fn duplicate_keys_keep_the_last_value_like_json_parse() {
    assert_eq!(canon(r#"{"a":1,"a":2}"#), r#"{"a":2}"#);
}

#[test]
fn strings_are_escaped_like_json_stringify() {
    assert_eq!(
        canon(r#""\u0000\u001f\b\f\n\r\t\"\\/""#),
        r#""\u0000\u001f\b\f\n\r\t\"\\/""#
    );
    // Not escaped by JSON.stringify: DEL, U+2028, non-ASCII, astral characters.
    assert_eq!(canon(r#""\u007f é𝄞""#), "\"\u{7f}\u{2028}é𝄞\"");
    assert_eq!(canon(r#""é""#), "\"é\"");
}

#[test]
fn lone_surrogates_are_rejected_not_guessed() {
    assert!(canonicalize_str(r#""\ud800""#).is_err());
}

#[test]
fn numbers_print_like_javascript() {
    let cases = [
        ("2.0", "2"),
        ("1.0", "1"),
        ("-0", "0"),
        ("-0.0", "0"),
        ("0.1e1", "1"),
        ("100", "100"),
        ("1e2", "100"),
        ("2.5e+3", "2500"),
        ("0.000001", "0.000001"),
        ("1e-6", "0.000001"),
        ("1e-7", "1e-7"),
        ("-1.5e-6", "-0.0000015"),
        ("1.2345678901234568e-05", "0.000012345678901234568"),
        ("1e-21", "1e-21"),
        ("1.5e-21", "1.5e-21"),
        ("123e-20", "1.23e-18"),
        ("1e20", "100000000000000000000"),
        ("1e21", "1e+21"),
        ("123456789012345678901234567890", "1.2345678901234568e+29"),
        ("12345678901234567890", "12345678901234567000"),
        ("9007199254740993", "9007199254740992"),
        ("1e308", "1e+308"),
        ("1.7976931348623157e308", "1.7976931348623157e+308"),
        ("5e-324", "5e-324"),
        ("0.1", "0.1"),
        ("-42", "-42"),
        // Beyond double range JSON.parse gives ±Infinity; JSON.stringify writes null.
        ("1E400", "null"),
        ("-1e400", "null"),
    ];
    for (input, expected) in cases {
        assert_eq!(
            canon(&format!("[{input}]")),
            format!("[{expected}]"),
            "input {input}"
        );
    }
}

#[test]
fn numbers_in_the_sign_string_use_javascript_formatting() {
    assert_eq!(js_number_to_string(1_796_200_000_000.0), "1796200000000");
    assert_eq!(js_number_to_string(1e21), "1e+21");
    assert_eq!(js_number_to_string(-0.0), "0");
}

#[test]
fn canonical_message_ids() {
    assert!(is_canonical_message_id(
        "11111111-2222-4333-8444-555555555555"
    ));
    assert!(!is_canonical_message_id(
        "11111111-2222-4333-8444-55555555555A"
    ));
    assert!(!is_canonical_message_id(
        "urn:uuid:11111111-2222-4333-8444-555555555555"
    ));
    assert!(!is_canonical_message_id("11111111222243338444555555555555"));
}

#[test]
fn round_trip_with_a_fresh_key() {
    let key = signing_key_from_pkcs8_hex(
        "302e020100300506032b657004220420a0a1a2a3a4a5a6a7a8a9aaabacadaeafb0b1b2b3b4b5b6b7b8b9babbbcbdbebf",
    )
    .unwrap();
    let env = sign_envelope(
        &EnvelopeDraft {
            id: "0f0e0d0c-0b0a-4909-8807-060504030201".into(),
            channel: "intel-exchange".into(),
            kind: "intel".into(),
            sequence: 0,
            timestamp: 1_796_300_000_123,
            payload: json!({"message": "hello from rust", "tags": ["a", "b"], "score": 0.5}),
        },
        &key,
    );
    assert_eq!(verify_envelope(&env, &public_key_hex(&key)), Ok(()));
}
