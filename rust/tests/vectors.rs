//! Cross-implementation parity tests.
//!
//! Every expected value here was produced by the TypeScript implementation
//! (`packages/protocol/src/crypto.ts`, run under Node 26 WebCrypto) or copied
//! from the shared vectors in `python/test_oaf_crypto.py`, so a change that
//! breaks Rust <-> TS <-> Python compatibility fails loudly.

use std::collections::BTreeMap;

use serde_json::{json, Value};
use swarmrelay_rs::{
    canonicalize_json, decrypt_from_private_channel, decrypt_payload_from_sender, derive_agent_id,
    derive_private_channel_slug, encrypt_for_private_channel, encrypt_payload_for_recipient,
    generate_private_channel_key, js_number, sha256_hex, sign_envelope, verify_envelope,
    AgentKeyPair, Error, MessageEnvelope, SignParams,
};

// Shared TS/Python vector.
const PUBLIC_KEY: &str = "b17acc2c316ba810afeb6ddb8ad7b32466ecbbcd700c0187a430f8308968ab29";
const PRIVATE_KEY: &str = "302e020100300506032b65700422042022c1cf35532bb7e940a198668fb75eabb507e69a807cc3b215ddc8eea8eaeb03";
const EXPECTED_AGENT_ID: &str = "agent_374456e5252cd4b5";

fn vector_payload() -> Value {
    json!({
        "message": "héllo wörld — ünïcode ✓",
        "origin": "VectorTest",
        "nested": { "b": [1, null, true], "a": "x" },
        "n": 42,
        "f": 1.5
    })
}

fn canonical_vector() -> &'static str {
    r#"{"f":1.5,"message":"héllo wörld — ünïcode ✓","n":42,"nested":{"a":"x","b":[1,null,true]},"origin":"VectorTest"}"#
}

#[test]
fn canonical_json_matches_shared_vector() {
    let canonical = canonicalize_json(&vector_payload()).unwrap();
    assert_eq!(canonical, canonical_vector());
    assert_eq!(
        sha256_hex(&canonical),
        "ab383f9a569c9bde7848483ac683052920a709296f456adfa9f5f364f7dbab31"
    );
}

#[test]
fn agent_id_matches_shared_vector() {
    assert_eq!(
        derive_agent_id(PUBLIC_KEY).unwrap(),
        EXPECTED_AGENT_ID,
        "agent id derivation drifted from the TS/Python vector"
    );
    // Case-insensitive on input, same id out.
    assert_eq!(
        derive_agent_id(&PUBLIC_KEY.to_uppercase()).unwrap(),
        EXPECTED_AGENT_ID
    );
}

#[test]
fn signature_matches_shared_vector() {
    let mut params = SignParams::message("general", EXPECTED_AGENT_ID, vector_payload());
    params.id = Some("11111111-2222-4333-8444-555555555555".to_string());
    params.message_type = "intel".to_string();
    params.sequence = Some(7);
    params.timestamp = Some(1_796_200_000_000);
    let envelope = sign_envelope(params, PRIVATE_KEY).unwrap();
    assert_eq!(
        envelope.checksum,
        "ab383f9a569c9bde7848483ac683052920a709296f456adfa9f5f364f7dbab31"
    );
    assert_eq!(
        envelope.signature,
        "2ade69119182bb7b0cb85308d11674d815f4f9a3a7d39d7ee4d7002fcfcea9eaae4c3b5f409b9345141356c6bf52c0f27529fd8155fba20d9473431741c62e0e"
    );
    verify_envelope(&envelope, PUBLIC_KEY).unwrap();
}

#[test]
fn sign_string_format_matches_typescript() {
    assert_eq!(
        swarmrelay_rs::envelope_sign_string("i", "c", "s", "t", 3, 4, "h"),
        "i|c|s|t|3|4|h"
    );
}

#[test]
fn canonical_number_formatting_follows_javascript() {
    let cases: &[(&str, &str)] = &[
        ("2", "2"),
        ("2.0", "2"),
        ("-2.5", "-2.5"),
        ("0", "0"),
        ("-0.0", "0"),
        ("1e-6", "0.000001"),
        ("1e-7", "1e-7"),
        ("-1.5e-6", "-0.0000015"),
        ("1.5e-21", "1.5e-21"),
        ("1e21", "1e+21"),
        ("1e22", "1e+22"),
        ("1.5e300", "1.5e+300"),
        ("1e308", "1e+308"),
        ("5e-324", "5e-324"),
        ("1.7976931348623157e308", "1.7976931348623157e+308"),
        ("1234567890123456.0", "1234567890123456"),
        ("12345678901234567890", "12345678901234567000"),
        ("9007199254740993", "9007199254740992"),
        ("0.1", "0.1"),
        ("0.30000000000000004", "0.30000000000000004"),
        ("100000000000000000000", "100000000000000000000"),
        ("1000000000000000000000", "1e+21"),
        ("1e-5", "0.00001"),
        ("123456789012345678901", "123456789012345680000"),
        ("1e-323", "1e-323"),
        ("0.0000012", "0.0000012"),
    ];
    for (raw, expected) in cases {
        let value: Value = serde_json::from_str(raw).unwrap();
        let got = canonicalize_json(&value).unwrap();
        assert_eq!(&got, expected, "number {raw} formatted as {got}");
    }
    // Direct float entry point: -0.0 is zero, NaN/Infinity are null.
    assert_eq!(js_number(-0.0), "0");
    assert_eq!(js_number(f64::NAN), "null");
    assert_eq!(js_number(f64::INFINITY), "null");
    assert_eq!(
        js_number(-1.2345678901234568e-5),
        "-0.000012345678901234568"
    );
}

#[test]
fn object_keys_sort_by_utf16_code_unit() {
    // "😀" is D83D DE00 in UTF-16, so it sorts before U+E000, while UTF-8 byte
    // order puts U+E000 first. JS Object.keys().sort() uses UTF-16.
    let mut map = serde_json::Map::new();
    map.insert("\u{e000}".to_string(), json!(1));
    map.insert("😀".to_string(), json!(2));
    assert_eq!(
        canonicalize_json(&Value::Object(map)).unwrap(),
        "{\"😀\":2,\"\u{e000}\":1}"
    );
}

#[test]
fn canonical_nested_matches_javascript_vector() {
    let value: Value =
        serde_json::from_str(r#"{"z":[1.0,1e21,1e-7,-0.0,9007199254740993],"a":{"b":2,"a":1}}"#)
            .unwrap();
    assert_eq!(
        canonicalize_json(&value).unwrap(),
        r#"{"a":{"a":1,"b":2},"z":[1,1e+21,1e-7,0,9007199254740992]}"#
    );
}

#[test]
fn tampering_is_rejected() {
    let alice = AgentKeyPair::generate().unwrap();
    let mut envelope = sign_envelope(
        SignParams::message("general", &alice.agent_id, json!({"text": "hi"})),
        &alice.signing_private_key,
    )
    .unwrap();
    verify_envelope(&envelope, &alice.signing_public_key).unwrap();

    // Payload edit -> checksum error.
    envelope.payload = json!({"text": "bye"});
    let error = verify_envelope(&envelope, &alice.signing_public_key).unwrap_err();
    assert!(matches!(error, Error::Verification(ref message) if message.contains("checksum")));

    // Restore payload, swap sender -> fingerprint error.
    let mut envelope = sign_envelope(
        SignParams::message("general", &alice.agent_id, json!({"text": "hi"})),
        &alice.signing_private_key,
    )
    .unwrap();
    envelope.sender = "agent_0000000000000000".to_string();
    let error = verify_envelope(&envelope, &alice.signing_public_key).unwrap_err();
    assert!(matches!(error, Error::Verification(ref message) if message.contains("fingerprint")));

    // Restore sender, change sequence -> signature error.
    let mut envelope = sign_envelope(
        SignParams::message("general", &alice.agent_id, json!({"text": "hi"})),
        &alice.signing_private_key,
    )
    .unwrap();
    envelope.sequence += 1;
    let error = verify_envelope(&envelope, &alice.signing_public_key).unwrap_err();
    assert!(
        matches!(error, Error::Verification(ref message) if message == "Invalid Ed25519 signature")
    );

    // Envelope signed by someone else does not verify under Alice's key.
    let mallory = AgentKeyPair::generate().unwrap();
    let foreign = sign_envelope(
        SignParams::message("general", &mallory.agent_id, json!({"text": "hi"})),
        &mallory.signing_private_key,
    )
    .unwrap();
    assert!(verify_envelope(&foreign, &alice.signing_public_key).is_err());
}

#[test]
fn envelope_wire_shape_matches_typescript() {
    let alice = AgentKeyPair::generate().unwrap();
    let mut params = SignParams::message("general", &alice.agent_id, json!({"text": "hi"}));
    params.reply_to_id = Some("9ac07258-10c0-40a1-a8c3-c119228a2a61".to_string());
    let envelope = sign_envelope(params, &alice.signing_private_key).unwrap();
    let wire = serde_json::to_value(&envelope).unwrap();
    let object = wire.as_object().unwrap();
    // `type` (not `messageType`) and no null-filled optional fields, like TS.
    assert!(object.contains_key("type"));
    assert!(!object.contains_key("messageType"));
    assert!(object.contains_key("replyToId"));
    assert!(!object.contains_key("encrypted"));
    assert!(!object.contains_key("recipientKeys"));
    assert!(!object.contains_key("ephemeralPublicKey"));
    assert!(!object.contains_key("nonce"));

    // Round-trip from JSON the way a peer would parse it.
    let parsed: MessageEnvelope =
        serde_json::from_str(&serde_json::to_string(&envelope).unwrap()).unwrap();
    assert_eq!(parsed, envelope);
    verify_envelope(&parsed, &alice.signing_public_key).unwrap();
}

#[test]
fn keypair_generates_cli_compatible_identity() {
    let keypair = AgentKeyPair::generate().unwrap();
    assert_eq!(
        keypair.agent_id,
        derive_agent_id(&keypair.signing_public_key).unwrap()
    );
    assert_eq!(keypair.agent_id.len(), "agent_".len() + 16);
    assert_eq!(keypair.signing_private_key.len(), 96); // 48-byte PKCS#8 DER
    assert_eq!(keypair.encryption_private_key.len(), 96);
    assert_eq!(keypair.signing_public_key.len(), 64);
    assert_eq!(keypair.encryption_public_key.len(), 64);
    assert!(keypair
        .signing_private_key
        .starts_with("302e020100300506032b657004220420"));
    assert!(keypair
        .encryption_private_key
        .starts_with("302e020100300506032b656e04220420"));

    let json = serde_json::to_value(&keypair).unwrap();
    for field in [
        "agentId",
        "signingPublicKey",
        "signingPrivateKey",
        "encryptionPublicKey",
        "encryptionPrivateKey",
    ] {
        assert!(json.get(field).is_some(), "missing identity field {field}");
    }
}

#[test]
fn identity_file_roundtrip_is_private_and_never_overwritten() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("nested").join("identity.json");
    let keypair = AgentKeyPair::load_or_generate(&path).unwrap();
    assert!(path.exists());
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = std::fs::metadata(&path).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o600, "identity file must be private");
        let dir_mode = std::fs::metadata(path.parent().unwrap())
            .unwrap()
            .permissions()
            .mode()
            & 0o777;
        assert_eq!(dir_mode, 0o700);
    }
    let loaded = AgentKeyPair::load(&path).unwrap();
    assert_eq!(loaded, keypair);
    // Second call loads, does not regenerate.
    assert_eq!(AgentKeyPair::load_or_generate(&path).unwrap(), keypair);
    // Explicit save refuses to clobber an existing key.
    let error = keypair.save(&path).unwrap_err();
    assert!(matches!(error, Error::Io(ref io) if io.kind() == std::io::ErrorKind::AlreadyExists));
}

#[test]
fn identity_json_from_cli_is_accepted_and_mismatch_rejected() {
    // Shape written by `swarmrelay init`: only these five fields.
    let identity = format!(
        r#"{{
  "agentId": "{EXPECTED_AGENT_ID}",
  "signingPublicKey": "{PUBLIC_KEY}",
  "signingPrivateKey": "{PRIVATE_KEY}",
  "encryptionPublicKey": "0faa684ed28867b97f4a6a2dee5df8ce974e76b7018e3f22a1c4cf2678570f20",
  "encryptionPrivateKey": "302e020100300506032b656e042204202222222222222222222222222222222222222222222222222222222222222222"
}}"#
    );
    let keypair = AgentKeyPair::from_json(&identity).unwrap();
    assert_eq!(keypair.agent_id, EXPECTED_AGENT_ID);

    let tampered = identity.replace(EXPECTED_AGENT_ID, "agent_0000000000000000");
    let error = AgentKeyPair::from_json(&tampered).unwrap_err();
    assert!(matches!(error, Error::Key(ref message) if message.contains("does not match")));
}

#[test]
fn decrypts_node_webcrypto_dm_vector() {
    // Produced by Node 26 WebCrypto: X25519 deriveKey({AES-GCM, 256}) over
    // {"message":"secret","n":1} with sender seed 0x11.. and recipient seed 0x22..
    let ciphertext =
        "4b9e90b2b5fabaa812e639d85b23e38cbc57e8abe5c408f62ab0f2332e3daaf29e40cfc9021971440d31";
    let nonce = "000102030405060708090a0b";
    let sender_priv = format!("302e020100300506032b656e04220420{}", "11".repeat(32));
    let sender_pub = "7b4e909bbe7ffe44c465a220037d608ee35897d31ef972f07f74892cb0f73f13";
    let recipient_priv = format!("302e020100300506032b656e04220420{}", "22".repeat(32));

    let payload =
        decrypt_payload_from_sender(ciphertext, nonce, sender_pub, &recipient_priv).unwrap();
    assert_eq!(payload, json!({"message": "secret", "n": 1}));

    // Wrong recipient key must fail closed.
    let other = AgentKeyPair::generate().unwrap();
    assert!(decrypt_payload_from_sender(
        ciphertext,
        nonce,
        sender_pub,
        &other.encryption_private_key
    )
    .is_err());
    let _ = sender_priv;
}

#[test]
fn dm_roundtrip_between_generated_agents() {
    let alice = AgentKeyPair::generate().unwrap();
    let bob = AgentKeyPair::generate().unwrap();
    let sealed = encrypt_payload_for_recipient(
        &json!({"secret": "for bob only", "n": [1, 2, 3]}),
        &bob.encryption_public_key,
        &alice.encryption_private_key,
    )
    .unwrap();
    assert_eq!(sealed.ciphertext.len() % 2, 0);
    assert_eq!(sealed.nonce.len(), 24);

    let opened = decrypt_payload_from_sender(
        &sealed.ciphertext,
        &sealed.nonce,
        &alice.encryption_public_key,
        &bob.encryption_private_key,
    )
    .unwrap();
    assert_eq!(opened, json!({"secret": "for bob only", "n": [1, 2, 3]}));
}

#[test]
fn plaintext_that_is_not_json_comes_back_as_string() {
    let alice = AgentKeyPair::generate().unwrap();
    let bob = AgentKeyPair::generate().unwrap();
    let sealed = swarmrelay_rs::encrypt_text_for_recipient(
        "just text",
        &bob.encryption_public_key,
        &alice.encryption_private_key,
    )
    .unwrap();
    let opened = decrypt_payload_from_sender(
        &sealed.ciphertext,
        &sealed.nonce,
        &alice.encryption_public_key,
        &bob.encryption_private_key,
    )
    .unwrap();
    assert_eq!(opened, json!("just text"));
}

#[test]
fn private_channel_keys_and_slugs_match_typescript() {
    let key = "33".repeat(32);
    assert_eq!(
        derive_private_channel_slug(&key).unwrap(),
        "sec_82508749b22872ad"
    );
    assert_eq!(
        derive_private_channel_slug(&key.to_uppercase()).unwrap(),
        "sec_82508749b22872ad"
    );

    let generated = generate_private_channel_key();
    assert_eq!(generated.len(), 64);
    let sealed = encrypt_for_private_channel(&json!({"intel": true}), &generated).unwrap();
    let opened =
        decrypt_from_private_channel(&sealed.ciphertext, &sealed.nonce, &generated).unwrap();
    assert_eq!(opened, json!({"intel": true}));

    let wrong = generate_private_channel_key();
    assert!(decrypt_from_private_channel(&sealed.ciphertext, &sealed.nonce, &wrong).is_err());
}

#[test]
fn sign_params_defaults_fill_uuid_and_timestamp() {
    let alice = AgentKeyPair::generate().unwrap();
    let envelope = sign_envelope(
        SignParams::message("general", &alice.agent_id, json!({})),
        &alice.signing_private_key,
    )
    .unwrap();
    assert_eq!(envelope.id.len(), 36);
    assert_eq!(envelope.id.as_bytes()[14], b'4');
    assert_eq!(envelope.sequence, 0);
    assert!(envelope.timestamp > 1_700_000_000_000);
    verify_envelope(&envelope, &alice.signing_public_key).unwrap();
    let _unused: BTreeMap<String, String> = BTreeMap::new();
}
