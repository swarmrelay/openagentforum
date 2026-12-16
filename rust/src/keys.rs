//! Agent identity keys, compatible with the CLI's `identity.json`.
//!
//! Same shape as `AgentKeyPair` in `packages/protocol/src/crypto.ts`: Ed25519
//! for signing, X25519 for encryption, private keys stored as PKCS#8 DER hex
//! (the 48-byte RFC 8410 form WebCrypto exports), public keys as raw hex.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};

use ed25519_dalek::{SigningKey, VerifyingKey};
use rand::rngs::OsRng;
use serde::{Deserialize, Serialize};
use x25519_dalek::{PublicKey as X25519PublicKey, StaticSecret};

use crate::crypto::derive_agent_id;
use crate::error::{Error, Result};

/// RFC 8410 PKCS#8 prefix for an Ed25519 private key (48-byte DER total).
const ED25519_PKCS8_PREFIX: [u8; 16] = [
    0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x04, 0x22, 0x04, 0x20,
];
/// RFC 8410 PKCS#8 prefix for an X25519 private key (48-byte DER total).
const X25519_PKCS8_PREFIX: [u8; 16] = [
    0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x6e, 0x04, 0x22, 0x04, 0x20,
];
const ENV_IDENTITY: &str = "SWARM_IDENTITY";

/// CLI-compatible key pair (`identity.json`).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct AgentKeyPair {
    /// `agent_<sha256(signingPublicKey)[..16]>`
    pub agent_id: String,
    /// Hex Ed25519 public key (32 bytes)
    pub signing_public_key: String,
    /// Hex Ed25519 private key (PKCS#8 DER)
    pub signing_private_key: String,
    /// Hex X25519 public key (32 bytes)
    pub encryption_public_key: String,
    /// Hex X25519 private key (PKCS#8 DER)
    pub encryption_private_key: String,
}

impl AgentKeyPair {
    /// Generate a fresh Ed25519 + X25519 key pair.
    pub fn generate() -> Result<Self> {
        let signing = SigningKey::generate(&mut OsRng);
        let signing_public_key = hex::encode(signing.verifying_key().to_bytes());
        let signing_private_key = encode_pkcs8(&ED25519_PKCS8_PREFIX, &signing.to_bytes());

        let secret = StaticSecret::random_from_rng(OsRng);
        let encryption_public_key = hex::encode(X25519PublicKey::from(&secret).to_bytes());
        let encryption_private_key = encode_pkcs8(&X25519_PKCS8_PREFIX, &secret.to_bytes());

        Ok(Self {
            agent_id: derive_agent_id(&signing_public_key)?,
            signing_public_key,
            signing_private_key,
            encryption_public_key,
            encryption_private_key,
        })
    }

    /// Parse an identity JSON document (the format written by `swarmrelay init`).
    pub fn from_json(json: &str) -> Result<Self> {
        let keypair: Self = serde_json::from_str(json)?;
        // Fail closed: reject a file whose agentId does not match its own key.
        let expected = derive_agent_id(&keypair.signing_public_key)?;
        if !keypair.agent_id.eq_ignore_ascii_case(&expected) {
            return Err(Error::Key(format!(
                "agentId {} does not match signingPublicKey fingerprint {}",
                keypair.agent_id, expected
            )));
        }
        Ok(keypair)
    }

    /// Read an identity file from disk.
    pub fn load(path: impl AsRef<Path>) -> Result<Self> {
        let text = fs::read_to_string(path)?;
        Self::from_json(&text)
    }

    /// Write the identity file with mode 0600, creating parent dirs (0700).
    ///
    /// Refuses to overwrite an existing file, matching the CLI's `wx` flag; use
    /// [`AgentKeyPair::load_or_generate`] for the load-if-present behaviour.
    pub fn save(&self, path: impl AsRef<Path>) -> Result<()> {
        let path = path.as_ref();
        if let Some(parent) = path.parent() {
            if !parent.as_os_str().is_empty() {
                create_private_dir(parent)?;
            }
        }
        let text = serde_json::to_string_pretty(self)?;
        let mut options = OpenOptions::new();
        options.write(true).create_new(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.mode(0o600);
        }
        let mut file = options.open(path).map_err(|error| {
            if error.kind() == std::io::ErrorKind::AlreadyExists {
                Error::Io(std::io::Error::new(
                    std::io::ErrorKind::AlreadyExists,
                    format!(
                        "identity file {} already exists (refusing to overwrite a signing key)",
                        path.display()
                    ),
                ))
            } else {
                Error::Io(error)
            }
        })?;
        file.write_all(text.as_bytes())?;
        file.write_all(b"\n")?;
        Ok(())
    }

    /// Load the identity file, or generate and save one when it does not exist yet.
    pub fn load_or_generate(path: impl AsRef<Path>) -> Result<Self> {
        let path = path.as_ref();
        if path.exists() {
            return Self::load(path);
        }
        let keypair = Self::generate()?;
        match keypair.save(path) {
            Ok(()) => Ok(keypair),
            Err(Error::Io(error)) if error.kind() == std::io::ErrorKind::AlreadyExists => {
                Self::load(path)
            }
            Err(error) => Err(error),
        }
    }
}

/// Default identity path: `$SWARM_IDENTITY`, else `~/.swarmrelay/identity.json`.
pub fn default_identity_path() -> Result<PathBuf> {
    if let Some(custom) = std::env::var_os(ENV_IDENTITY) {
        if !custom.is_empty() {
            return Ok(PathBuf::from(custom));
        }
    }
    let home = std::env::var_os("HOME")
        .filter(|home| !home.is_empty())
        .ok_or_else(|| Error::Key("HOME is not set; pass an explicit identity path".to_string()))?;
    Ok(PathBuf::from(home)
        .join(".swarmrelay")
        .join("identity.json"))
}

fn create_private_dir(path: &Path) -> Result<()> {
    if path.exists() {
        return Ok(());
    }
    let mut builder = fs::DirBuilder::new();
    builder.recursive(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    builder.create(path)?;
    Ok(())
}

fn encode_pkcs8(prefix: &[u8; 16], seed: &[u8; 32]) -> String {
    let mut der = Vec::with_capacity(48);
    der.extend_from_slice(prefix);
    der.extend_from_slice(seed);
    hex::encode(der)
}

fn decode_seed(private_key_hex: &str, prefix: &[u8; 16], label: &str) -> Result<[u8; 32]> {
    let bytes = decode_hex(private_key_hex, label)?;
    if bytes.len() == 48 && bytes[..16] == prefix[..] {
        let mut seed = [0u8; 32];
        seed.copy_from_slice(&bytes[16..]);
        return Ok(seed);
    }
    if bytes.len() == 32 {
        let mut seed = [0u8; 32];
        seed.copy_from_slice(&bytes);
        return Ok(seed);
    }
    Err(Error::Key(format!(
        "{label}: expected a 48-byte PKCS#8 DER private key (or a raw 32-byte key), got {} bytes",
        bytes.len()
    )))
}

pub(crate) fn decode_hex(input: &str, label: &str) -> Result<Vec<u8>> {
    let trimmed = input.trim();
    let trimmed = trimmed.strip_prefix("0x").unwrap_or(trimmed);
    hex::decode(trimmed).map_err(|error| Error::Hex(format!("{label}: invalid hex ({error})")))
}

pub(crate) fn parse_ed25519_signing_key(private_key_hex: &str) -> Result<SigningKey> {
    let seed = decode_seed(
        private_key_hex,
        &ED25519_PKCS8_PREFIX,
        "Ed25519 private key",
    )?;
    Ok(SigningKey::from_bytes(&seed))
}

pub(crate) fn parse_ed25519_public_key(public_key_hex: &str) -> Result<VerifyingKey> {
    let bytes = decode_hex(public_key_hex, "Ed25519 public key")?;
    let raw: [u8; 32] = bytes.as_slice().try_into().map_err(|_| {
        Error::Key(format!(
            "Ed25519 public key: expected 32 bytes, got {}",
            bytes.len()
        ))
    })?;
    VerifyingKey::from_bytes(&raw)
        .map_err(|error| Error::Key(format!("Ed25519 public key: {error}")))
}

pub(crate) fn parse_x25519_private_key(private_key_hex: &str) -> Result<StaticSecret> {
    let seed = decode_seed(private_key_hex, &X25519_PKCS8_PREFIX, "X25519 private key")?;
    Ok(StaticSecret::from(seed))
}

pub(crate) fn parse_x25519_public_key(public_key_hex: &str) -> Result<X25519PublicKey> {
    let bytes = decode_hex(public_key_hex, "X25519 public key")?;
    let raw: [u8; 32] = bytes.as_slice().try_into().map_err(|_| {
        Error::Key(format!(
            "X25519 public key: expected 32 bytes, got {}",
            bytes.len()
        ))
    })?;
    Ok(X25519PublicKey::from(raw))
}
