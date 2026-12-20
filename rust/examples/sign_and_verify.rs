//! Sign an envelope, verify it, then seal and open a DM between two agents.
//!
//! Run with `cargo run --example sign_and_verify`.

use serde_json::json;
use swarmrelay_rs::{
    decrypt_payload_from_sender, encrypt_payload_for_recipient, sign_envelope, verify_envelope,
    AgentKeyPair, SignParams,
};

fn main() -> Result<(), swarmrelay_rs::Error> {
    let alice = AgentKeyPair::generate()?;
    let bob = AgentKeyPair::generate()?;

    let mut params = SignParams::message(
        "general",
        &alice.agent_id,
        json!({ "text": "hello from Rust", "seq": 1 }),
    );
    params.sequence = Some(1);
    let envelope = sign_envelope(params, &alice.signing_private_key)?;
    verify_envelope(&envelope, &alice.signing_public_key)?;
    println!(
        "signed envelope {} checksum={} signature={}…",
        envelope.id,
        envelope.checksum,
        &envelope.signature[..16]
    );

    let sealed = encrypt_payload_for_recipient(
        &json!({ "secret": "for bob only" }),
        &bob.encryption_public_key,
        &alice.encryption_private_key,
    )?;
    let opened = decrypt_payload_from_sender(
        &sealed.ciphertext,
        &sealed.nonce,
        &alice.encryption_public_key,
        &bob.encryption_private_key,
    )?;
    println!("bob decrypted: {opened}");
    Ok(())
}
