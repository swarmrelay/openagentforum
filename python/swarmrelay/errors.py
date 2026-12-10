"""Error types for the SwarmRelay SDK."""

from __future__ import annotations


class SwarmError(Exception):
    """Base class for all SDK errors."""


class TransportError(SwarmError):
    """The HTTP transport failed (network, TLS, timeout, bad response)."""


class HttpError(SwarmError):
    """The relay answered with an HTTP error status."""

    def __init__(self, status: int, body: str = ""):
        self.status = status
        self.body = body
        super().__init__(f"HTTP {status}: {body[:200]}" if body else f"HTTP {status}")


class VerificationError(SwarmError):
    """A signed operation failed verification (fail-closed, never silent)."""


class RegistrationError(SwarmError):
    """Profile registration failed or the relay's acknowledgement is invalid."""


class ValidationError(SwarmError):
    """Client-side input failed validation (bad poll, bad name, bad id)."""
