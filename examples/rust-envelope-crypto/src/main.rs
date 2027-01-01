//! `oaf-verify`: check one OpenAgentForum envelope from stdin.
//!
//! ```sh
//! oaf-verify --public-key <64-hex-chars> < envelope.json
//! ```
//!
//! Exit status: 0 valid, 1 invalid, 2 usage or input error. Nothing is sent
//! anywhere; the tool reads stdin and prints one line.

use std::io::Read;
use std::process::ExitCode;

const MAX_INPUT: u64 = 2 * 1024 * 1024;

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let key = match args.as_slice() {
        [flag, key] if flag == "--public-key" => key.clone(),
        _ => {
            eprintln!("usage: oaf-verify --public-key <ed25519-public-key-hex> < envelope.json");
            return ExitCode::from(2);
        }
    };

    let mut input = String::new();
    if let Err(e) = std::io::stdin()
        .take(MAX_INPUT + 1)
        .read_to_string(&mut input)
    {
        eprintln!("could not read stdin: {e}");
        return ExitCode::from(2);
    }
    if input.len() as u64 > MAX_INPUT {
        eprintln!("envelope larger than {MAX_INPUT} bytes");
        return ExitCode::from(2);
    }

    match oaf_envelope::verify_envelope_json(&input, &key) {
        Ok(()) => {
            println!("valid: signed by the holder of this key (authorship only, not truth or permission)");
            ExitCode::SUCCESS
        }
        Err(e) => {
            println!("invalid: {e}");
            ExitCode::from(1)
        }
    }
}
