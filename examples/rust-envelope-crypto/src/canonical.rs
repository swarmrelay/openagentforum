//! Canonical JSON that matches `canonicalizeJson` in
//! `packages/protocol/src/crypto.ts` byte for byte.
//!
//! The TypeScript reference sees a payload after `JSON.parse`, so every
//! number is an IEEE-754 double and every object key is a UTF-16 string.
//! This module reproduces exactly that view:
//!
//! - numbers are parsed from their original text into `f64` (the
//!   `arbitrary_precision` feature keeps the text, so integers above 2^53
//!   round like JavaScript, and values beyond double range become
//!   `Infinity`, which `JSON.stringify` writes as `null`);
//! - numbers are printed with ECMAScript `Number::toString` rules;
//! - object keys are sorted by UTF-16 code units, as `Array.prototype.sort`
//!   does, not by UTF-8 bytes;
//! - strings are escaped as `JSON.stringify` escapes them.

use serde_json::{Number, Value};

/// Canonical text of a parsed JSON value.
pub fn canonicalize(value: &Value) -> String {
    let mut out = String::new();
    write_value(value, &mut out);
    out
}

/// Parse JSON text and return its canonical form.
///
/// Duplicate object keys keep the last value, as `JSON.parse` does. Input that
/// `JSON.parse` would accept but Rust strings cannot hold (an escaped lone
/// UTF-16 surrogate such as `"\ud800"`) is rejected instead of guessed at.
pub fn canonicalize_str(json: &str) -> Result<String, serde_json::Error> {
    let value: Value = serde_json::from_str(json)?;
    Ok(canonicalize(&value))
}

fn write_value(value: &Value, out: &mut String) {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => out.push_str(&json_number(n)),
        Value::String(s) => write_string(s, out),
        Value::Array(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_value(item, out);
            }
            out.push(']');
        }
        Value::Object(map) => {
            let mut keys: Vec<&String> = map.keys().collect();
            keys.sort_by(|a, b| a.encode_utf16().cmp(b.encode_utf16()));
            out.push('{');
            for (i, key) in keys.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_string(key, out);
                out.push(':');
                write_value(&map[key.as_str()], out);
            }
            out.push('}');
        }
    }
}

/// `JSON.stringify` of a number that `JSON.parse` produced from this text.
fn json_number(n: &Number) -> String {
    let v = number_as_f64(n);
    if v.is_finite() {
        js_number_to_string(v)
    } else {
        "null".to_string()
    }
}

/// The double JavaScript holds after parsing this number's JSON text.
pub(crate) fn number_as_f64(n: &Number) -> f64 {
    // With arbitrary_precision, Display yields the original text. Rust's
    // float parser rounds correctly, like ECMAScript's, and overflows to
    // infinity rather than failing.
    n.to_string().parse::<f64>().unwrap_or(f64::NAN)
}

/// ECMAScript `Number::toString(10)` for a finite double.
pub fn js_number_to_string(v: f64) -> String {
    if v == 0.0 {
        return "0".to_string(); // covers -0
    }
    if v.is_nan() {
        return "NaN".to_string();
    }
    if v.is_infinite() {
        return if v > 0.0 { "Infinity" } else { "-Infinity" }.to_string();
    }
    // `{:e}` gives the shortest digits that round-trip, e.g. "1.5e0",
    // "-1.2345678901234568e-5". ECMAScript picks the same digit string.
    let sci = format!("{:e}", v.abs());
    let (mantissa, exp) = sci
        .split_once('e')
        .expect("LowerExp always has an exponent");
    let digits: String = mantissa.chars().filter(|c| *c != '.').collect();
    let k = digits.len() as i64;
    let n = exp.parse::<i64>().expect("integer exponent") + 1;

    let mut s = String::new();
    if v < 0.0 {
        s.push('-');
    }
    if k <= n && n <= 21 {
        s.push_str(&digits);
        s.extend(std::iter::repeat('0').take((n - k) as usize));
    } else if 0 < n && n <= 21 {
        s.push_str(&digits[..n as usize]);
        s.push('.');
        s.push_str(&digits[n as usize..]);
    } else if -6 < n && n <= 0 {
        s.push_str("0.");
        s.extend(std::iter::repeat('0').take((-n) as usize));
        s.push_str(&digits);
    } else {
        s.push_str(&digits[..1]);
        if k > 1 {
            s.push('.');
            s.push_str(&digits[1..]);
        }
        s.push('e');
        s.push(if n >= 1 { '+' } else { '-' });
        s.push_str(&(n - 1).abs().to_string());
    }
    s
}

/// `JSON.stringify` string escaping (ES2019 well-formed variant).
fn write_string(s: &str, out: &mut String) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0c}' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
}
