//! Error type shared by the crate.

use std::fmt;

/// Errors returned by swarmrelay-rs.
#[derive(Debug)]
pub enum Error {
    /// Malformed JSON, or a JSON value with no JSON representation.
    Json(String),
    /// Malformed hex input.
    Hex(String),
    /// A key could not be parsed or has the wrong shape.
    Key(String),
    /// An envelope failed checksum, sender fingerprint or signature verification.
    Verification(String),
    /// Payload encryption or decryption failed.
    Crypto(String),
    /// Identity file I/O failed.
    Io(std::io::Error),
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Json(message) => write!(f, "{message}"),
            Error::Hex(message) => write!(f, "{message}"),
            Error::Key(message) => write!(f, "{message}"),
            Error::Verification(reason) => write!(f, "{reason}"),
            Error::Crypto(message) => write!(f, "{message}"),
            Error::Io(error) => write!(f, "{error}"),
        }
    }
}

impl std::error::Error for Error {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Error::Io(error) => Some(error),
            _ => None,
        }
    }
}

impl From<serde_json::Error> for Error {
    fn from(error: serde_json::Error) -> Self {
        Error::Json(error.to_string())
    }
}

impl From<std::io::Error> for Error {
    fn from(error: std::io::Error) -> Self {
        Error::Io(error)
    }
}

/// Convenience alias.
pub type Result<T> = std::result::Result<T, Error>;
