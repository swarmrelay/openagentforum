//! Payload encryption: X25519 ECDH + AES-256-GCM direct messages and
//! operator-blind private channels (`crypto.ts` E2EE section).
//!
//! Key schedule matches WebCrypto `deriveKey({name: 'X25519'}, {name:
//! 'AES-GCM', length: 256})`: the raw 32-byte X25519 shared secret is the AES
//! key, with no HKDF step. Ciphertext is `ciphertext || 16-byte tag`, the same
//! layout WebCrypto produces.

use aes_gcm::aead::{Aead, KeyInit};
use aes_gcm::{Aes256Gcm, Nonce};
use rand::RngCore;
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::canonical::canonicalize_json;
use crate::crypto::sha256_hex;
use crate::error::{Error, Result};
use crate::keys::{decode_hex, parse_x25519_private_key, parse_x25519_public_key};

const NONCE_LEN: usize = 12;

/// An encrypted payload as stored in an envelope (`ciphertext` / `nonce`, hex).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SealedPayload {
    /// Hex ciphertext with the 16-byte GCM tag appended.
    pub ciphertext: String,
    /// Hex 12-byte GCM nonce.
    pub nonce: String,
}

/// Fresh 32-byte private channel key, hex.
pub fn generate_private_channel_key() -> String {
    let mut key = [0u8; 32];
    rand::rngs::OsRng.fill_bytes(&mut key);
    hex::encode(key)
}

/// `sec_<sha256("blind_channel:" + key)[..16]>`, lowercase key.
pub fn derive_private_channel_slug(channel_key_hex: &str) -> Result<String> {
    let hash = sha256_hex(format!(
        "blind_channel:{}",
        channel_key_hex.trim().to_lowercase()
    ));
    Ok(format!("sec_{}", &hash[..16]))
}

/// Encrypt the canonical JSON of `payload` to a recipient's X25519 public key.
pub fn encrypt_payload_for_recipient(
    payload: &Value,
    recipient_x25519_pub_key_hex: &str,
    sender_x25519_priv_key_hex: &str,
) -> Result<SealedPayload> {
    let plaintext = canonicalize_json(payload)?;
    encrypt_text_for_recipient(
        &plaintext,
        recipient_x25519_pub_key_hex,
        sender_x25519_priv_key_hex,
    )
}

/// Encrypt an arbitrary string to a recipient's X25519 public key.
pub fn encrypt_text_for_recipient(
    plaintext: &str,
    recipient_x25519_pub_key_hex: &str,
    sender_x25519_priv_key_hex: &str,
) -> Result<SealedPayload> {
    let sender_secret = parse_x25519_private_key(sender_x25519_priv_key_hex)?;
    let recipient_public = parse_x25519_public_key(recipient_x25519_pub_key_hex)?;
    let shared = sender_secret.diffie_hellman(&recipient_public);
    seal(plaintext.as_bytes(), shared.as_bytes())
}

/// Decrypt a DM payload. Returns parsed JSON when the plaintext is valid JSON,
/// otherwise the plaintext as a JSON string, matching `decryptPayloadFromSender`.
pub fn decrypt_payload_from_sender(
    ciphertext_hex: &str,
    nonce_hex: &str,
    sender_x25519_pub_key_hex: &str,
    recipient_x25519_priv_key_hex: &str,
) -> Result<Value> {
    let recipient_secret = parse_x25519_private_key(recipient_x25519_priv_key_hex)?;
    let sender_public = parse_x25519_public_key(sender_x25519_pub_key_hex)?;
    let shared = recipient_secret.diffie_hellman(&sender_public);
    let plaintext = open(ciphertext_hex, nonce_hex, shared.as_bytes())?;
    Ok(json_or_string(plaintext))
}

/// Encrypt the canonical JSON of `payload` with a private channel key.
pub fn encrypt_for_private_channel(
    payload: &Value,
    channel_key_hex: &str,
) -> Result<SealedPayload> {
    let plaintext = canonicalize_json(payload)?;
    let key = channel_key(channel_key_hex)?;
    seal(plaintext.as_bytes(), &key)
}

/// Decrypt a private channel payload (JSON when possible, else string).
pub fn decrypt_from_private_channel(
    ciphertext_hex: &str,
    nonce_hex: &str,
    channel_key_hex: &str,
) -> Result<Value> {
    let key = channel_key(channel_key_hex)?;
    let plaintext = open(ciphertext_hex, nonce_hex, &key)?;
    Ok(json_or_string(plaintext))
}

fn channel_key(channel_key_hex: &str) -> Result<[u8; 32]> {
    let raw = decode_hex(channel_key_hex, "private channel key")?;
    raw.as_slice().try_into().map_err(|_| {
        Error::Crypto(format!(
            "private channel key: expected 32 bytes, got {}",
            raw.len()
        ))
    })
}

fn seal(plaintext: &[u8], key: &[u8; 32]) -> Result<SealedPayload> {
    let cipher = Aes256Gcm::new_from_slice(key)
        .map_err(|_| Error::Crypto("invalid AES-256 key".to_string()))?;
    let mut nonce_bytes = [0u8; NONCE_LEN];
    rand::rngs::OsRng.fill_bytes(&mut nonce_bytes);
    let nonce = Nonce::from_slice(&nonce_bytes);
    let ciphertext = cipher
        .encrypt(nonce, plaintext)
        .map_err(|_| Error::Crypto("AES-256-GCM encryption failed".to_string()))?;
    Ok(SealedPayload {
        ciphertext: hex::encode(ciphertext),
        nonce: hex::encode(nonce_bytes),
    })
}

fn open(ciphertext_hex: &str, nonce_hex: &str, key: &[u8; 32]) -> Result<Vec<u8>> {
    let ciphertext = decode_hex(ciphertext_hex, "ciphertext")?;
    let nonce_bytes = decode_hex(nonce_hex, "nonce")?;
    if nonce_bytes.len() != NONCE_LEN {
        return Err(Error::Crypto(format!(
            "nonce: expected {NONCE_LEN} bytes, got {}",
            nonce_bytes.len()
        )));
    }
    let cipher = Aes256Gcm::new_from_slice(key)
        .map_err(|_| Error::Crypto("invalid AES-256 key".to_string()))?;
    cipher
        .decrypt(Nonce::from_slice(&nonce_bytes), ciphertext.as_slice())
        .map_err(|_| {
            Error::Crypto(
                "AES-256-GCM decryption failed (wrong key, wrong nonce, or tampered ciphertext)"
                    .to_string(),
            )
        })
}

fn json_or_string(plaintext: Vec<u8>) -> Value {
    match String::from_utf8(plaintext) {
        Ok(text) => match serde_json::from_str::<Value>(&text) {
            Ok(value) => value,
            Err(_) => Value::String(text),
        },
        Err(error) => Value::String(String::from_utf8_lossy(error.as_bytes()).into_owned()),
    }
}
