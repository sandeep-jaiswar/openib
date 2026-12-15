//! Content-addressed landing zone and canonical JSON.
//!
//! This crate replaces `python/ob/canonical.py` (dumps, sha256) and the
//! path rules in `python/ob/fetch.py` (landing_path, manifest_path). It is
//! accepted only when it produces the same bytes as the Python reference,
//! which `tests/parity.rs` and `tests/test_manifest_parity.py` check against
//! vectors in `testdata/parity.json`.
//!
//! There is deliberately no float variant in [`Value`]. Money and quantities
//! are strings (Python writes a Decimal as a JSON string, D4), so the type
//! system enforces the same rule the Python encoder enforces at runtime.

use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fmt::{self, Write as _};
use std::fs::File;
use std::io::{self, Read};
use std::path::{Path, PathBuf};

/// A JSON value with a canonical form. Keys are kept sorted by construction.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Value {
    Null,
    Bool(bool),
    Int(i64),
    Str(String),
    Array(Vec<Value>),
    Object(BTreeMap<String, Value>),
}

#[derive(Debug)]
pub enum Error {
    /// The string is not 64 lowercase hex characters.
    InvalidDigest(String),
    /// The landing zone has no blob with this digest.
    Missing(String),
    /// The blob on disk hashes to something else.
    Corrupt {
        expected: String,
        actual: String,
    },
    Io(io::Error),
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::InvalidDigest(d) => write!(f, "not a sha256 digest: {d:?}"),
            Error::Missing(d) => write!(f, "blob {d} is not in the landing zone"),
            Error::Corrupt { expected, actual } => {
                write!(f, "blob {expected} is corrupt (hashes to {actual})")
            }
            Error::Io(e) => write!(f, "io: {e}"),
        }
    }
}

impl std::error::Error for Error {}

impl From<io::Error> for Error {
    fn from(e: io::Error) -> Self {
        Error::Io(e)
    }
}

/// Canonical serialisation: keys sorted, compact separators, and every
/// character outside printable ASCII escaped, exactly as Python's
/// `json.dumps(sort_keys=True, separators=(",", ":"))` with `ensure_ascii`.
pub fn dumps(value: &Value) -> String {
    let mut out = String::new();
    write_value(value, &mut out);
    out
}

fn write_value(value: &Value, out: &mut String) {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(true) => out.push_str("true"),
        Value::Bool(false) => out.push_str("false"),
        Value::Int(n) => {
            let _ = write!(out, "{n}");
        }
        Value::Str(s) => write_str(s, out),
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
            out.push('{');
            for (i, (key, val)) in map.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_str(key, out);
                out.push(':');
                write_value(val, out);
            }
            out.push('}');
        }
    }
}

fn write_str(s: &str, out: &mut String) {
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0c}' => out.push_str("\\f"),
            ' '..='~' => out.push(ch),
            _ => {
                // UTF-16 units, so characters above U+FFFF become surrogate pairs.
                let mut buf = [0u16; 2];
                for unit in ch.encode_utf16(&mut buf) {
                    let _ = write!(out, "\\u{unit:04x}");
                }
            }
        }
    }
    out.push('"');
}

fn hex(bytes: impl AsRef<[u8]>) -> String {
    let mut s = String::with_capacity(bytes.as_ref().len() * 2);
    for b in bytes.as_ref() {
        let _ = write!(s, "{b:02x}");
    }
    s
}

/// sha256 of in-memory bytes, lowercase hex.
pub fn sha256_hex(data: &[u8]) -> String {
    hex(Sha256::digest(data))
}

/// sha256 of a file, streamed in 1 MiB chunks, lowercase hex.
pub fn sha256_file(path: &Path) -> io::Result<String> {
    let mut file = File::open(path)?;
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 1 << 20];
    loop {
        let n = file.read(&mut buf)?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(hex(hasher.finalize()))
}

/// True for exactly 64 lowercase hex characters. Anything else could escape
/// the landing directory when used as a path component.
pub fn is_sha256_hex(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

/// `root/raw/<first two hex>/<digest>`, matching `fetch.landing_path`.
pub fn landing_path(root: &Path, sha256: &str) -> Result<PathBuf, Error> {
    if !is_sha256_hex(sha256) {
        return Err(Error::InvalidDigest(sha256.to_string()));
    }
    Ok(root.join("raw").join(&sha256[..2]).join(sha256))
}

/// `root/manifests/<logical_date>/<source_id>.json`, matching `fetch.manifest_path`.
pub fn manifest_path(root: &Path, logical_date: &str, source_id: &str) -> PathBuf {
    root.join("manifests")
        .join(logical_date)
        .join(format!("{source_id}.json"))
}

/// Confirms a landing blob exists and hashes to its own name (D1). This is the
/// check `fetch.load_blob` makes before a transform reads bytes.
pub fn verify_blob(root: &Path, sha256: &str) -> Result<PathBuf, Error> {
    let path = landing_path(root, sha256)?;
    if !path.exists() {
        return Err(Error::Missing(sha256.to_string()));
    }
    let actual = sha256_file(&path)?;
    if actual != sha256 {
        return Err(Error::Corrupt {
            expected: sha256.to_string(),
            actual,
        });
    }
    Ok(path)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sha256_known_vector() {
        assert_eq!(
            sha256_hex(b"abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
    }

    #[test]
    fn escapes_like_python_ensure_ascii() {
        let v = Value::Str("a\"b\\c\n\u{01}\u{7f}é🙂".to_string());
        assert_eq!(
            dumps(&v),
            "\"a\\\"b\\\\c\\n\\u0001\\u007f\\u00e9\\ud83d\\ude42\""
        );
    }

    #[test]
    fn keys_are_sorted_and_compact() {
        let mut m = BTreeMap::new();
        m.insert("z".to_string(), Value::Int(1));
        m.insert(
            "a".to_string(),
            Value::Array(vec![Value::Null, Value::Bool(true)]),
        );
        assert_eq!(dumps(&Value::Object(m)), r#"{"a":[null,true],"z":1}"#);
    }

    #[test]
    fn rejects_path_traversal_digests() {
        assert!(landing_path(Path::new("/x"), "../../etc/passwd").is_err());
        assert!(landing_path(Path::new("/x"), &"A".repeat(64)).is_err());
        assert!(landing_path(Path::new("/x"), &"a".repeat(64)).is_ok());
    }
}
