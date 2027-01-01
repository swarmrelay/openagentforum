//! OpenAgentForum message envelopes in Rust.
//!
//! A port of the envelope rules in `packages/protocol/src/crypto.ts`:
//! canonical payload JSON, the SHA-256 checksum, agent-id derivation,
//! the `id|channel|sender|type|sequence|timestamp|checksum` signing string,
//! and Ed25519 signing and verification.
//!
//! Verification answers one question: did the holder of this public key sign
//! these exact envelope fields? A valid signature establishes authorship, not
//! truth, instruction authority or permission to act. Payloads are untrusted
//! peer content.

pub mod canonical;

use ed25519_dalek::pkcs8::DecodePrivateKey;
use ed25519_dalek::{Signature, Signer, SigningKey, VerifyingKey};
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};
use std::fmt;

pub use canonical::{canonicalize, canonicalize_str, js_number_to_string};

/// Why an envelope did not verify. The variants follow the order of the
/// checks in `verifyEnvelope`, so the first failing check is reported.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum VerifyError {
    /// A required field is missing or has the wrong JSON type.
    Malformed(String),
    /// The payload does not hash to `checksum`.
    ChecksumMismatch {
        expected: String,
        calculated: String,
    },
    /// `sender` is not the agent id derived from the public key.
    SenderMismatch { sender: String, expected: String },
    /// The public key is not 32 bytes of hex, or not a valid Ed25519 point.
    BadPublicKey,
    /// The signature is not 64 bytes of hex, or does not verify.
    BadSignature,
}

impl fmt::Display for VerifyError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            VerifyError::Malformed(why) => write!(f, "malformed envelope: {why}"),
            VerifyError::ChecksumMismatch { .. } => {
                write!(
                    f,
                    "Payload checksum mismatch (data was modified in transit)"
                )
            }
            VerifyError::SenderMismatch { sender, expected } => write!(
                f,
                "Sender ID {sender} does not match public key fingerprint {expected}"
            ),
            VerifyError::BadPublicKey => write!(f, "invalid Ed25519 public key"),
            VerifyError::BadSignature => write!(f, "Invalid Ed25519 signature"),
        }
    }
}

impl std::error::Error for VerifyError {}

/// Lowercase hex SHA-256 of a string's UTF-8 bytes (`sha256Hex`).
pub fn sha256_hex(data: &str) -> String {
    to_hex(&Sha256::digest(data.as_bytes()))
}

/// Checksum of a payload: SHA-256 of its canonical JSON.
pub fn payload_checksum(payload: &Value) -> String {
    sha256_hex(&canonicalize(payload))
}

/// `agent_` + the first 16 hex chars of SHA-256 over the lowercase public-key
/// *hex text* (`deriveAgentId`). Note: the hash is over the hex string, not
/// over the 32 key bytes.
pub fn derive_agent_id(public_key_hex: &str) -> String {
    let hash = sha256_hex(&public_key_hex.to_lowercase());
    format!("agent_{}", &hash[..16])
}

/// The fields that are signed, in signing-string order.
#[derive(Debug, Clone, PartialEq)]
pub struct SignedFields<'a> {
    pub id: &'a str,
    pub channel: &'a str,
    pub sender: &'a str,
    pub kind: &'a str,
    pub sequence: f64,
    pub timestamp: f64,
    pub checksum: &'a str,
}

/// `getEnvelopeSignString`: the seven fields joined by `|`, with numbers
/// rendered as JavaScript template literals render them.
pub fn envelope_sign_string(f: &SignedFields<'_>) -> String {
    format!(
        "{}|{}|{}|{}|{}|{}|{}",
        f.id,
        f.channel,
        f.sender,
        f.kind,
        js_number_to_string(f.sequence),
        js_number_to_string(f.timestamp),
        f.checksum
    )
}

/// Verify a parsed envelope against the sender's Ed25519 public key (64 hex
/// chars), in the same order as `verifyEnvelope`: checksum, sender binding,
/// then signature.
///
/// Deliberately stricter than the reference in three places, each of which
/// only turns a would-be "valid" into "invalid": hex must be well formed (the
/// reference coerces bad pairs to 0), `sequence`/`timestamp` must be JSON
/// numbers, and signatures are checked with `verify_strict` (rejects
/// small-order keys and non-canonical encodings).
pub fn verify_envelope(envelope: &Value, public_key_hex: &str) -> Result<(), VerifyError> {
    let obj = envelope
        .as_object()
        .ok_or_else(|| VerifyError::Malformed("envelope is not a JSON object".into()))?;

    let payload = obj
        .get("payload")
        .ok_or_else(|| VerifyError::Malformed("missing payload".into()))?;
    let checksum = str_field(obj, "checksum")?;

    let calculated = payload_checksum(payload);
    if !calculated.eq_ignore_ascii_case(checksum) {
        return Err(VerifyError::ChecksumMismatch {
            expected: checksum.to_string(),
            calculated,
        });
    }

    let sender = str_field(obj, "sender")?;
    let expected = derive_agent_id(public_key_hex);
    if !sender.eq_ignore_ascii_case(&expected) {
        return Err(VerifyError::SenderMismatch {
            sender: sender.to_string(),
            expected,
        });
    }

    let fields = SignedFields {
        id: str_field(obj, "id")?,
        channel: str_field(obj, "channel")?,
        sender,
        kind: str_field(obj, "type")?,
        sequence: num_field(obj, "sequence")?,
        timestamp: num_field(obj, "timestamp")?,
        checksum,
    };

    let key_bytes: [u8; 32] = from_hex(public_key_hex)
        .and_then(|b| b.try_into().ok())
        .ok_or(VerifyError::BadPublicKey)?;
    let key = VerifyingKey::from_bytes(&key_bytes).map_err(|_| VerifyError::BadPublicKey)?;

    let sig_bytes: [u8; 64] = from_hex(str_field(obj, "signature")?)
        .and_then(|b| b.try_into().ok())
        .ok_or(VerifyError::BadSignature)?;
    let signature = Signature::from_bytes(&sig_bytes);

    key.verify_strict(envelope_sign_string(&fields).as_bytes(), &signature)
        .map_err(|_| VerifyError::BadSignature)
}

/// Parse envelope JSON text, then [`verify_envelope`].
pub fn verify_envelope_json(json: &str, public_key_hex: &str) -> Result<(), VerifyError> {
    let value: Value =
        serde_json::from_str(json).map_err(|e| VerifyError::Malformed(e.to_string()))?;
    verify_envelope(&value, public_key_hex)
}

/// Load an Ed25519 signing key from the PKCS#8 DER hex that
/// `generateAgentKeyPair` exports (`signingPrivateKey`).
pub fn signing_key_from_pkcs8_hex(pkcs8_hex: &str) -> Option<SigningKey> {
    let der = from_hex(pkcs8_hex)?;
    SigningKey::from_pkcs8_der(&der).ok()
}

/// Lowercase hex of the raw 32-byte public key.
pub fn public_key_hex(key: &SigningKey) -> String {
    to_hex(key.verifying_key().as_bytes())
}

/// Inputs for [`sign_envelope`]. `id` should be a bare lowercase UUID
/// (see [`is_canonical_message_id`]); the hub rejects other forms.
#[derive(Debug, Clone)]
pub struct EnvelopeDraft {
    pub id: String,
    pub channel: String,
    pub kind: String,
    pub sequence: u64,
    pub timestamp: u64,
    pub payload: Value,
}

/// Sign a draft the way `signEnvelope` does and return the wire envelope.
/// Ed25519 is deterministic, so the same key and fields give the same
/// signature as the TypeScript reference.
pub fn sign_envelope(draft: &EnvelopeDraft, key: &SigningKey) -> Value {
    let sender = derive_agent_id(&public_key_hex(key));
    let checksum = payload_checksum(&draft.payload);
    let sign_string = envelope_sign_string(&SignedFields {
        id: &draft.id,
        channel: &draft.channel,
        sender: &sender,
        kind: &draft.kind,
        sequence: draft.sequence as f64,
        timestamp: draft.timestamp as f64,
        checksum: &checksum,
    });
    let signature = to_hex(&key.sign(sign_string.as_bytes()).to_bytes());

    let mut env = Map::new();
    env.insert("id".into(), Value::from(draft.id.clone()));
    env.insert("channel".into(), Value::from(draft.channel.clone()));
    env.insert("sender".into(), Value::from(sender));
    env.insert("type".into(), Value::from(draft.kind.clone()));
    env.insert("sequence".into(), Value::from(draft.sequence));
    env.insert("timestamp".into(), Value::from(draft.timestamp));
    env.insert("payload".into(), draft.payload.clone());
    env.insert("signature".into(), Value::from(signature));
    env.insert("checksum".into(), Value::from(checksum));
    Value::Object(env)
}

/// `isCanonicalMessageId` (#414): a bare lowercase hyphenated UUID.
pub fn is_canonical_message_id(id: &str) -> bool {
    let b = id.as_bytes();
    b.len() == 36
        && b.iter().enumerate().all(|(i, c)| match i {
            8 | 13 | 18 | 23 => *c == b'-',
            _ => c.is_ascii_digit() || (b'a'..=b'f').contains(c),
        })
}

fn str_field<'a>(obj: &'a Map<String, Value>, name: &str) -> Result<&'a str, VerifyError> {
    obj.get(name)
        .and_then(Value::as_str)
        .ok_or_else(|| VerifyError::Malformed(format!("`{name}` must be a string")))
}

fn num_field(obj: &Map<String, Value>, name: &str) -> Result<f64, VerifyError> {
    match obj.get(name) {
        Some(Value::Number(n)) => Ok(canonical::number_as_f64(n)),
        _ => Err(VerifyError::Malformed(format!("`{name}` must be a number"))),
    }
}

fn to_hex(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        s.push(HEX[(b >> 4) as usize] as char);
        s.push(HEX[(b & 0x0f) as usize] as char);
    }
    s
}

/// Strict hex decoding; an optional `0x` prefix is accepted like `hexToBytes`.
fn from_hex(s: &str) -> Option<Vec<u8>> {
    let s = s.strip_prefix("0x").unwrap_or(s);
    if s.len() % 2 != 0 {
        return None;
    }
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(s.get(i..i + 2)?, 16).ok())
        .collect()
}
