//! Byte-for-byte parity with the Python reference. The vectors come from
//! testdata/generate.py, which imports python/ob/canonical.py.

use ob_manifest::{dumps, sha256_file, sha256_hex, verify_blob, Error, Value};
use serde_json::Value as Json;
use std::collections::BTreeMap;
use std::fs;
use std::path::PathBuf;

fn crate_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
}

fn repo_root() -> PathBuf {
    crate_dir().join("../..")
}

fn to_value(j: &Json) -> Value {
    match j {
        Json::Null => Value::Null,
        Json::Bool(b) => Value::Bool(*b),
        Json::Number(n) => Value::Int(
            n.as_i64()
                .unwrap_or_else(|| panic!("non-integer number in vectors: {n}")),
        ),
        Json::String(s) => Value::Str(s.clone()),
        Json::Array(items) => Value::Array(items.iter().map(to_value).collect()),
        Json::Object(map) => Value::Object(
            map.iter()
                .map(|(k, v)| (k.clone(), to_value(v)))
                .collect::<BTreeMap<_, _>>(),
        ),
    }
}

fn load() -> Json {
    let text = fs::read_to_string(crate_dir().join("testdata/parity.json")).unwrap();
    serde_json::from_str(&text).unwrap()
}

#[test]
fn canonical_dumps_matches_python_for_every_vector() {
    let doc = load();
    let vectors = doc["vectors"].as_array().unwrap();
    assert!(vectors.len() >= 10, "vector set shrank");
    for v in vectors {
        let name = v["name"].as_str().unwrap();
        let got = dumps(&to_value(&v["input"]));
        assert_eq!(got, v["dumps"].as_str().unwrap(), "dumps mismatch: {name}");
        assert_eq!(
            sha256_hex(got.as_bytes()),
            v["sha256"].as_str().unwrap(),
            "sha256 mismatch: {name}"
        );
    }
}

#[test]
fn file_hashes_match_python_for_committed_fixtures() {
    let doc = load();
    for f in doc["files"].as_array().unwrap() {
        let path = repo_root().join(f["path"].as_str().unwrap());
        let got = sha256_file(&path).unwrap();
        assert_eq!(got, f["sha256"].as_str().unwrap(), "{}", path.display());
    }
}

#[test]
fn landing_zone_detects_corruption() {
    let root = std::env::temp_dir().join(format!("ob-manifest-test-{}", std::process::id()));
    let _ = fs::remove_dir_all(&root);
    let payload = b"payload bytes";
    let sha = sha256_hex(payload);
    let path = root.join("raw").join(&sha[..2]).join(&sha);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    fs::write(&path, payload).unwrap();
    assert!(verify_blob(&root, &sha).is_ok());

    fs::write(&path, b"tampered").unwrap();
    match verify_blob(&root, &sha) {
        Err(Error::Corrupt { expected, .. }) => assert_eq!(expected, sha),
        other => panic!("expected Corrupt, got {other:?}"),
    }
    assert!(matches!(
        verify_blob(&root, &"0".repeat(64)),
        Err(Error::Missing(_))
    ));
    let _ = fs::remove_dir_all(&root);
}
