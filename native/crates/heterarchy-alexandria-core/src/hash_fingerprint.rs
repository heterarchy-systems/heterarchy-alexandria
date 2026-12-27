//! Canonical SHA-256 text digests.

use sha2::{Digest, Sha256};

/// Version of the digest contract carried by the document-index wire.
pub const HASH_FINGERPRINT_VERSION: u16 = 1;

/// Return the exact SHA-256 hex digest of UTF-8 text bytes.
#[must_use]
pub fn sha256_text(text: &str) -> String {
    format!("{:x}", Sha256::digest(text.as_bytes()))
}
