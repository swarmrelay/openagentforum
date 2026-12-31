//! Canonical JSON, byte-identical to `JSON.stringify` with recursively sorted keys.
//!
//! Port of `canonicalizeJson` in `packages/protocol/src/crypto.ts`. The checksum
//! inside a signed envelope is taken over this string, so every implementation
//! has to agree on it byte for byte: keys sort by UTF-16 code unit (like
//! `Object.keys().sort()`), numbers follow the ECMAScript `Number::toString`
//! placement rules (decimal for `1e-6 <= |v| < 1e21`, exponential outside), and
//! NaN/Infinity serialize as `null` (they cannot occur in `serde_json::Value`).

use std::cmp::Ordering;

use serde_json::Value;

use crate::error::{Error, Result};

/// Deterministic JSON stringify: keys recursively sorted, no spacing, JS number
/// formatting. Mirrors `canonicalizeJson` in `packages/protocol/src/crypto.ts`.
pub fn canonicalize_json(value: &Value) -> Result<String> {
    write_value(value)
}

fn write_value(value: &Value) -> Result<String> {
    match value {
        Value::Null => Ok("null".to_string()),
        Value::Bool(true) => Ok("true".to_string()),
        Value::Bool(false) => Ok("false".to_string()),
        Value::Number(number) => Ok(write_number(number)),
        Value::String(text) => serde_json::to_string(text).map_err(Error::from),
        Value::Array(items) => {
            let mut parts = Vec::with_capacity(items.len());
            for item in items {
                parts.push(write_value(item)?);
            }
            Ok(format!("[{}]", parts.join(",")))
        }
        Value::Object(map) => {
            let mut keys: Vec<&String> = map.keys().collect();
            keys.sort_by(|a, b| utf16_cmp(a, b));
            let mut parts = Vec::with_capacity(keys.len());
            for key in keys {
                let canonical = write_value(&map[key])?;
                let quoted_key = serde_json::to_string(key).map_err(Error::from)?;
                parts.push(format!("{quoted_key}:{canonical}"));
            }
            Ok(format!("{{{}}}", parts.join(",")))
        }
    }
}

fn write_number(number: &serde_json::Number) -> String {
    if let Some(unsigned) = number.as_u64() {
        // JS numbers are doubles: integers beyond 2^53 must be rendered as the
        // double a JS parser would have produced.
        if unsigned > MAX_SAFE_INTEGER {
            return js_number(unsigned as f64);
        }
        return unsigned.to_string();
    }
    if let Some(signed) = number.as_i64() {
        if signed.unsigned_abs() > MAX_SAFE_INTEGER {
            return js_number(signed as f64);
        }
        return signed.to_string();
    }
    js_number(number.as_f64().unwrap_or(f64::NAN))
}

const MAX_SAFE_INTEGER: u64 = 9_007_199_254_740_992; // 2^53

/// Format a float the way `JSON.stringify` does (ECMAScript `Number::toString`).
///
/// Rust's `Display` for `f64` yields the shortest digit string that round-trips
/// to the same double (no exponent), just like Python's `repr`; re-render those
/// digits with the JS placement rules: decimal for `1e-6 <= |v| < 1e21`,
/// exponential outside. Never use a fixed-precision format: that rounds away
/// the shortest digits (e.g. `1.2345678901234568e-05` must stay
/// `0.000012345678901234568`).
pub fn js_number(value: f64) -> String {
    if value.is_nan() || value.is_infinite() {
        return "null".to_string(); // JSON.stringify(NaN/Infinity) === 'null'
    }
    if value == 0.0 {
        return "0".to_string(); // JSON.stringify(-0) === '0'
    }
    let sign = if value < 0.0 { "-" } else { "" };
    let text = format!("{}", value.abs());
    // Split the shortest digits and track abs(value) == digits * 10^exp10.
    let (int_part, frac_part) = match text.split_once('.') {
        Some((int_part, frac_part)) => (int_part, frac_part),
        None => (text.as_str(), ""),
    };
    let mut exp10 = -(frac_part.len() as i32);
    let mut digits = format!("{int_part}{frac_part}");
    // Drop leading zeros.
    let first_significant = digits
        .find(|c| c != '0')
        .unwrap_or(digits.len().saturating_sub(1));
    digits.drain(..first_significant);
    if digits.is_empty() {
        digits.push('0');
    }
    // Drop trailing zeros, folding them into the exponent.
    let trimmed_len = digits.trim_end_matches('0').len();
    exp10 += (digits.len() - trimmed_len) as i32;
    digits.truncate(trimmed_len.max(1));
    let digits = if digits.is_empty() {
        "0".to_string()
    } else {
        digits
    };

    let k = digits.len() as i32; // significant digit count
    let n = k + exp10; // decimal point sits after n digits (JS spec terms)
    if k <= n && n <= 21 {
        return format!("{sign}{digits}{}", "0".repeat((n - k) as usize));
    }
    if 0 < n && n <= 21 {
        let (head, tail) = digits.split_at(n as usize);
        return format!("{sign}{head}.{tail}");
    }
    if -6 < n && n <= 0 {
        return format!("{sign}0.{}{digits}", "0".repeat((-n) as usize));
    }
    let exp_out = n - 1;
    let mantissa = if k == 1 {
        digits
    } else {
        format!("{}.{}", &digits[..1], &digits[1..])
    };
    let exp_sign = if exp_out >= 0 { '+' } else { '-' };
    format!("{sign}{mantissa}e{exp_sign}{}", exp_out.abs())
}

/// Compare two strings by UTF-16 code unit, which is how JS `.sort()` orders
/// object keys. Rust's `str` ordering is by UTF-8 byte, which differs for
/// characters above U+FFFF (surrogate pairs) versus U+E000..U+FFFF.
pub fn utf16_cmp(a: &str, b: &str) -> Ordering {
    a.encode_utf16().cmp(b.encode_utf16())
}
