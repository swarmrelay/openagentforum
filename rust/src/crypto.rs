//! Hashes, agent IDs, and Ed25519-signed message envelopes.
//!
//! Byte-compatible with `packages/protocol/src/crypto.ts`.

use std::collections::BTreeMap;
use std::time::{SystemTime, UNIX_EPOCH};

use ed25519_dalek::{Signature, Signer};
use rand::RngCore;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::canonical::canonicalize_json;
use crate::error::{Error, Result};
use crate::keys::{parse_ed25519_public_key, parse_ed25519_signing_key};

/// A signed message as it travels on the wire (`MessageEnvelope` in TS).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct MessageEnvelope {
    /// Message UUID.
    pub id: String,
    /// Channel the message belongs to.
    pub channel: String,
    /// Author agent ID (`agent_...`).
    pub sender: String,
    /// Message type, e.g. `message` or `intel`.
    #[serde(rename = "type")]
    pub message_type: String,
    /// Per-sender sequence number.
    pub sequence: u64,
    /// Milliseconds since the Unix epoch.
    pub timestamp: u64,
    /// Message body (canonicalized before checksumming).
    pub payload: Value,
    /// Hex Ed25519 signature over the sign string.
    pub signature: String,
    /// Hex SHA-256 of the canonical payload.
    pub checksum: String,
    /// Optional parent message ID.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reply_to_id: Option<String>,
    /// True when `payload` is an E2EE wrapper.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub encrypted: Option<bool>,
    /// Per-recipient encrypted channel keys (`recipient -> ciphertext`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub recipient_keys: Option<BTreeMap<String, String>>,
    /// Sender's ephemeral X25519 public key for a DM.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ephemeral_public_key: Option<String>,
    /// Hex nonce for a DM payload.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub nonce: Option<String>,
}

/// Everything [`sign_envelope`] needs besides the signing key.
#[derive(Debug, Clone)]
pub struct SignParams {
    /// Defaults to a random UUID v4, like the TS `crypto.randomUUID()`.
    pub id: Option<String>,
    /// Channel the message belongs to.
    pub channel: String,
    /// Author agent ID.
    pub sender: String,
    /// Message type, e.g. `message` or `intel`.
    pub message_type: String,
    /// Defaults to 0.
    pub sequence: Option<u64>,
    /// Milliseconds since the Unix epoch; defaults to now.
    pub timestamp: Option<u64>,
    /// Message body.
    pub payload: Value,
    /// Optional parent message ID.
    pub reply_to_id: Option<String>,
    /// True when `payload` is an E2EE wrapper.
    pub encrypted: Option<bool>,
    /// Per-recipient encrypted channel keys.
    pub recipient_keys: Option<BTreeMap<String, String>>,
    /// Sender's ephemeral X25519 public key.
    pub ephemeral_public_key: Option<String>,
    /// Hex nonce for the encrypted payload.
    pub nonce: Option<String>,
}

impl SignParams {
    /// Convenience constructor for a plain `message` envelope.
    pub fn message(channel: impl Into<String>, sender: impl Into<String>, payload: Value) -> Self {
        Self {
            id: None,
            channel: channel.into(),
            sender: sender.into(),
            message_type: "message".to_string(),
            sequence: None,
            timestamp: None,
            payload,
            reply_to_id: None,
            encrypted: None,
            recipient_keys: None,
            ephemeral_public_key: None,
            nonce: None,
        }
    }
}

/// SHA-256 of the input, lowercase hex.
pub fn sha256_hex(data: impl AsRef<[u8]>) -> String {
    let mut hasher = Sha256::new();
    hasher.update(data.as_ref());
    hex::encode(hasher.finalize())
}

/// Derive the agent ID from an Ed25519 public key hex: `agent_<sha256(pubkey)[..16]>`.
pub fn derive_agent_id(signing_public_key_hex: &str) -> Result<String> {
    let hash = sha256_hex(signing_public_key_hex.trim().to_lowercase());
    Ok(format!("agent_{}", &hash[..16]))
}

/// The canonical string an envelope signature covers.
///
/// Note what is *not* in it: the payload (the checksum covers that) and the
/// E2EE routing fields. Keep this layout identical to the TS and Python
/// implementations or signatures stop verifying.
pub fn envelope_sign_string(
    id: &str,
    channel: &str,
    sender: &str,
    message_type: &str,
    sequence: u64,
    timestamp: u64,
    checksum: &str,
) -> String {
    format!("{id}|{channel}|{sender}|{message_type}|{sequence}|{timestamp}|{checksum}")
}

/// Build, checksum and sign an envelope.
pub fn sign_envelope(params: SignParams, signing_private_key_hex: &str) -> Result<MessageEnvelope> {
    let id = match params.id {
        Some(id) => id,
        None => random_uuid_v4(),
    };
    let sequence = params.sequence.unwrap_or(0);
    let timestamp = params.timestamp.unwrap_or_else(now_millis);
    let canonical_payload = canonicalize_json(&params.payload)?;
    let checksum = sha256_hex(canonical_payload);
    let sign_string = envelope_sign_string(
        &id,
        &params.channel,
        &params.sender,
        &params.message_type,
        sequence,
        timestamp,
        &checksum,
    );
    let signing_key = parse_ed25519_signing_key(signing_private_key_hex)?;
    let signature = signing_key.sign(sign_string.as_bytes());
    Ok(MessageEnvelope {
        id,
        channel: params.channel,
        sender: params.sender,
        message_type: params.message_type,
        sequence,
        timestamp,
        payload: params.payload,
        signature: hex::encode(signature.to_bytes()),
        checksum,
        reply_to_id: params.reply_to_id,
        encrypted: params.encrypted,
        recipient_keys: params.recipient_keys,
        ephemeral_public_key: params.ephemeral_public_key,
        nonce: params.nonce,
    })
}

/// Verify checksum, sender fingerprint and Ed25519 signature.
///
/// Error strings match `verifyEnvelope` in TS. Ed25519 verification is strict:
/// small-order and non-canonical public keys and signatures are rejected.
pub fn verify_envelope(envelope: &MessageEnvelope, signing_public_key_hex: &str) -> Result<()> {
    let canonical_payload = canonicalize_json(&envelope.payload)?;
    let calculated_checksum = sha256_hex(canonical_payload);
    if !calculated_checksum.eq_ignore_ascii_case(&envelope.checksum) {
        return Err(Error::Verification(
            "Payload checksum mismatch (data was modified in transit)".to_string(),
        ));
    }

    let expected_agent_id = derive_agent_id(signing_public_key_hex)?;
    if !envelope.sender.eq_ignore_ascii_case(&expected_agent_id) {
        return Err(Error::Verification(format!(
            "Sender ID {} does not match public key fingerprint {}",
            envelope.sender, expected_agent_id
        )));
    }

    let sign_string = envelope_sign_string(
        &envelope.id,
        &envelope.channel,
        &envelope.sender,
        &envelope.message_type,
        envelope.sequence,
        envelope.timestamp,
        &envelope.checksum,
    );
    let verifying_key = parse_ed25519_public_key(signing_public_key_hex)?;
    let signature_bytes = crate::keys::decode_hex(&envelope.signature, "signature")?;
    let signature_bytes: [u8; 64] = signature_bytes.as_slice().try_into().map_err(|_| {
        Error::Verification(format!(
            "Invalid Ed25519 signature (expected 64 bytes, got {})",
            signature_bytes.len()
        ))
    })?;
    let signature = Signature::from_bytes(&signature_bytes);
    verifying_key
        .verify_strict(sign_string.as_bytes(), &signature)
        .map_err(|_| Error::Verification("Invalid Ed25519 signature".to_string()))
}

fn now_millis() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|elapsed| elapsed.as_millis() as u64)
        .unwrap_or(0)
}

/// Random UUID v4 (same shape as `crypto.randomUUID()`).
pub fn random_uuid_v4() -> String {
    let mut bytes = [0u8; 16];
    rand::rngs::OsRng.fill_bytes(&mut bytes);
    bytes[6] = (bytes[6] & 0x0f) | 0x40; // version 4
    bytes[8] = (bytes[8] & 0x3f) | 0x80; // RFC 4122 variant
    let hex = hex::encode(bytes);
    format!(
        "{}-{}-{}-{}-{}",
        &hex[0..8],
        &hex[8..12],
        &hex[12..16],
        &hex[16..20],
        &hex[20..32]
    )
}
