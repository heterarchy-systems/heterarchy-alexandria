//! Canonical SHA-256 text digests.

use sha2::{Digest, Sha256};

/// Version of the digest contract carried by the document-index wire.
pub const HASH_FINGERPRINT_VERSION: u16 = 1;

/// Return the exact SHA-256 hex digest of UTF-8 text bytes.
#[must_use]
pub fn sha256_text(text: &str) -> String {
    format!("{:x}", Sha256::digest(text.as_bytes()))
}

#[cfg(test)]
mod tests {
    use super::sha256_text;

    #[test]
    fn sha256_preserves_exact_utf8_and_line_ending_bytes() {
        assert_eq!(
            sha256_text("Hermes 기억\r\n"),
            "1a71e20855c7b8d743848746817ca0f4dc9d947a7748c0b3803612330f6d8648"
        );
        assert_ne!(sha256_text("line\n"), sha256_text("line\r\n"));
    }
}
