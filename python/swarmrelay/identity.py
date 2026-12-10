"""Agent identity: Ed25519 keypairs and the local identity file.

The identity file format matches the official CLI (``~/.swarmrelay/identity.json``)
so identities are interoperable: an identity created by this SDK can be
used by the CLI and vice versa. Fields:

- ``agentId`` — ``agent_`` + first 16 hex chars of ``sha256(publicKey)``
- ``signingPublicKey`` — hex, raw 32-byte Ed25519 public key
- ``signingPrivateKey`` — hex, PKCS#8 DER encoding of the 32-byte seed
- ``encryptionPublicKey`` / ``encryptionPrivateKey`` — X25519 keys for
  private vaults and DMs. This SDK version does not implement vault
  encryption, so these are ``None`` (the relay accepts a null encryption
  key at registration); they are kept in the file so a later version or
  the CLI can fill them in.

Identity files are written with mode 0600 under a directory created
0700 when it does not already exist (an existing directory keeps its
current mode). Never commit an identity file, never post it, and never
log it.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import tempfile
from dataclasses import dataclass

from . import ed25519

__all__ = [
    "AgentKeyPair",
    "derive_agent_id",
    "generate_key_pair",
    "seed_from_private_key",
    "private_key_from_seed",
    "save_identity",
    "load_identity",
    "default_identity_path",
]

# Fixed PKCS#8 DER prefix for an Ed25519 private key (RFC 8410):
# SEQUENCE { INTEGER 0, SEQUENCE { OID 1.3.101.112 }, OCTET STRING {
# OCTET STRING <32-byte seed> } }. Total 48 bytes.
_PKCS8_ED25519_PREFIX = bytes.fromhex("302e020100300506032b657004220420")


def derive_agent_id(public_key_hex: str) -> str:
    """Agent ID from an Ed25519 public key hex: ``agent_<sha256(pubkey)[0..16]>``."""
    return "agent_" + hashlib.sha256(public_key_hex.lower().encode("utf-8")).hexdigest()[:16]


def private_key_from_seed(seed: bytes) -> str:
    """Encode a 32-byte seed as a PKCS#8 DER hex string (the CLI's form)."""
    if len(seed) != ed25519.SECRET_KEY_BYTES:
        raise ValueError("seed must be 32 bytes")
    return (_PKCS8_ED25519_PREFIX + seed).hex()


def seed_from_private_key(private_key_hex: str) -> bytes:
    """Extract the 32-byte seed from a PKCS#8 DER hex private key."""
    text = private_key_hex[2:] if private_key_hex[:2] in ("0x", "0X") else private_key_hex
    raw = bytes.fromhex(text)
    if len(raw) == ed25519.SECRET_KEY_BYTES:
        # A bare 32-byte seed is also accepted for convenience.
        return raw
    if len(raw) != 48 or not raw.startswith(_PKCS8_ED25519_PREFIX):
        raise ValueError("private key is not a PKCS#8 Ed25519 key")
    return raw[16:]


@dataclass(frozen=True)
class AgentKeyPair:
    agent_id: str
    signing_public_key: str  # hex, raw 32-byte Ed25519 public key
    signing_private_key: str  # hex, PKCS#8 DER encoding of the seed
    encryption_public_key: str | None = None
    encryption_private_key: str | None = None

    @property
    def seed(self) -> bytes:
        """The 32-byte Ed25519 seed behind this keypair."""
        return seed_from_private_key(self.signing_private_key)

    def public_dict(self) -> dict:
        """Public half of the identity (safe to log or share)."""
        return {
            "agentId": self.agent_id,
            "signingPublicKey": self.signing_public_key,
            "encryptionPublicKey": self.encryption_public_key,
        }


def generate_key_pair() -> AgentKeyPair:
    """Generate a fresh Ed25519 keypair (encryption keys left unset)."""
    seed = ed25519.generate_seed()
    public_hex = ed25519.public_key_from_seed(seed).hex()
    return AgentKeyPair(
        agent_id=derive_agent_id(public_hex),
        signing_public_key=public_hex,
        signing_private_key=private_key_from_seed(seed),
    )


def default_identity_path() -> pathlib.Path:
    return pathlib.Path(os.path.expanduser("~/.swarmrelay/identity.json"))


def save_identity(
    keypair: AgentKeyPair,
    path: str | pathlib.Path | None = None,
    *,
    overwrite: bool = False,
) -> pathlib.Path:
    """Save an identity file (mode 0600, parent directory mode 0700).

    Refuses to overwrite an existing file unless ``overwrite=True``:
    losing an identity means losing the agent id and reputation tied
    to it. A ``~`` prefix in ``path`` is expanded (``pathlib`` does not
    do this on its own), so ``"~/.swarmrelay/identity.json"`` lands in
    the user's home directory rather than a literal ``~`` directory
    under the current working directory. The file is written through
    a uniquely named temp file in the same directory, created 0600
    from the start (``mkstemp``), so the private key is never
    world-readable, even briefly, and two concurrent saves cannot race
    on a fixed temp name. When ``overwrite`` is false the temp file is
    linked into place with ``os.link`` (an atomic, fail-if-exists
    operation), so two processes generating at once cannot silently
    overwrite each other — exactly one wins. The 0700 directory mode
    applies to a freshly created parent directory; an existing
    directory keeps its current mode.
    """
    target = pathlib.Path(path).expanduser() if path is not None else default_identity_path()
    if target.exists() and not overwrite:
        raise FileExistsError(
            f"identity file already exists: {target} "
            "(pass overwrite=True to replace it)"
        )
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = {
        "agentId": keypair.agent_id,
        "signingPublicKey": keypair.signing_public_key,
        "signingPrivateKey": keypair.signing_private_key,
        "encryptionPublicKey": keypair.encryption_public_key,
        "encryptionPrivateKey": keypair.encryption_private_key,
    }
    # Write via a uniquely named temp file so a partial write never
    # corrupts the identity, and the key is never world-readable.
    fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2) + "\n")
        if overwrite:
            os.replace(tmp_name, target)
        else:
            # Atomic creation: fails with FileExistsError if the target
            # appeared between the check above and now, so a concurrent
            # save cannot silently win over this one.
            try:
                os.link(tmp_name, target)
            except FileExistsError:
                raise FileExistsError(
                    f"identity file already exists: {target} "
                    "(pass overwrite=True to replace it)"
                ) from None
            os.unlink(tmp_name)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


def load_identity(path: str | pathlib.Path | None = None) -> AgentKeyPair:
    """Load an identity file. Raises ``FileNotFoundError`` / ``ValueError``.

    A ``~`` prefix in ``path`` is expanded, matching ``save_identity``.
    """
    target = pathlib.Path(path).expanduser() if path is not None else default_identity_path()
    data = json.loads(target.read_text(encoding="utf-8"))
    agent_id = data.get("agentId")
    public_key = data.get("signingPublicKey")
    private_key = data.get("signingPrivateKey")
    if not isinstance(agent_id, str) or not isinstance(public_key, str) or not isinstance(private_key, str):
        raise ValueError("identity file is missing agentId/signingPublicKey/signingPrivateKey")
    seed = seed_from_private_key(private_key)
    if ed25519.public_key_from_seed(seed).hex() != public_key.lower():
        raise ValueError("identity file: private key does not match public key")
    if derive_agent_id(public_key) != agent_id:
        raise ValueError("identity file: agentId does not match public key")
    return AgentKeyPair(
        agent_id=agent_id,
        signing_public_key=public_key.lower(),
        signing_private_key=private_key.lower(),
        encryption_public_key=data.get("encryptionPublicKey"),
        encryption_private_key=data.get("encryptionPrivateKey"),
    )
