//! Deterministic Python-compatible Markdown chunking.

use std::error::Error;
use std::fmt::{Display, Formatter};
use std::sync::OnceLock;

use regex::Regex;
use serde::Serialize;

use crate::ComputeContractVersion;
use crate::document_analysis::{DocumentId, RelativeVaultPath};
use crate::text_compat::{is_python_whitespace, trim_python_whitespace};

/// Version of the Markdown chunking schema and algorithm.
pub const MARKDOWN_CHUNKING_VERSION: u16 = 1;

const HEADING_PATTERN_TEXT: &str = r"(?m)^(#{1,6})\s+(.+)$";
const MAX_DOCUMENTS_PER_BATCH: usize = 4_096;
const MAX_DOCUMENT_BYTES: usize = 16 * 1024 * 1024;
const MAX_BATCH_BYTES: usize = 128 * 1024 * 1024;
const MAX_CHUNKS_PER_DOCUMENT: usize = 1_000_000;

static HEADING_PATTERN: OnceLock<Result<Regex, regex::Error>> = OnceLock::new();

/// Explicit caller-selected chunk-size policy.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct ChunkPolicy {
    /// Maximum Python-character count in one raw split window.
    pub max_chars: usize,
    /// Target overlap carried into the next raw split window.
    pub overlap_chars: usize,
}

impl ChunkPolicy {
    /// Validate a deterministic chunking policy.
    ///
    /// # Errors
    ///
    /// Returns an error when `max_chars` is zero or the overlap cannot be
    /// represented safely by the bounded native implementation.
    pub fn new(max_chars: usize, overlap_chars: usize) -> Result<Self, ChunkBatchError> {
        if max_chars == 0 {
            return Err(ChunkBatchError::new("max_chars must be greater than zero"));
        }
        if overlap_chars > MAX_DOCUMENT_BYTES {
            return Err(ChunkBatchError::new(format!(
                "overlap_chars exceeds the {MAX_DOCUMENT_BYTES} character safety bound"
            )));
        }
        Ok(Self {
            max_chars,
            overlap_chars,
        })
    }
}

/// One already-read title/body pair submitted for deterministic chunking.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChunkDocumentInput<'text> {
    document_id: DocumentId,
    relative_path: RelativeVaultPath,
    title: &'text str,
    content: &'text str,
}

impl<'text> ChunkDocumentInput<'text> {
    /// Create one typed Markdown chunking input.
    ///
    /// # Errors
    ///
    /// Returns an error when the combined title/body exceeds the native bound.
    pub fn new(
        document_id: DocumentId,
        relative_path: RelativeVaultPath,
        title: &'text str,
        content: &'text str,
    ) -> Result<Self, ChunkBatchError> {
        validate_size(title, content, document_id.as_str())?;
        Ok(Self {
            document_id,
            relative_path,
            title,
            content,
        })
    }
}

/// Coarse-grained Markdown chunking request.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChunkBatch<'text> {
    policy: ChunkPolicy,
    documents: Vec<ChunkDocumentInput<'text>>,
}

impl<'text> ChunkBatch<'text> {
    /// Validate batch cardinality and aggregate bytes.
    ///
    /// # Errors
    ///
    /// Returns an error when the request exceeds deterministic safety bounds.
    pub fn new(
        policy: ChunkPolicy,
        documents: Vec<ChunkDocumentInput<'text>>,
    ) -> Result<Self, ChunkBatchError> {
        if documents.len() > MAX_DOCUMENTS_PER_BATCH {
            return Err(ChunkBatchError::new(format!(
                "chunk batch exceeds the {MAX_DOCUMENTS_PER_BATCH} item limit"
            )));
        }
        let total_bytes = documents.iter().try_fold(0_usize, |total, document| {
            let document_bytes = document
                .title
                .len()
                .checked_add(document.content.len())
                .ok_or_else(|| ChunkBatchError::new("chunk batch byte count overflow"))?;
            total
                .checked_add(document_bytes)
                .ok_or_else(|| ChunkBatchError::new("chunk batch byte count overflow"))
        })?;
        if total_bytes > MAX_BATCH_BYTES {
            return Err(ChunkBatchError::new(format!(
                "chunk batch exceeds the {MAX_BATCH_BYTES} byte limit"
            )));
        }
        Ok(Self { policy, documents })
    }
}

/// Invalid batch-level input or an impossible native invariant.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChunkBatchError {
    message: String,
}

impl ChunkBatchError {
    fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
        }
    }
}

impl Display for ChunkBatchError {
    fn fmt(&self, formatter: &mut Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(&self.message)
    }
}

impl Error for ChunkBatchError {}

/// Source selected by the deterministic chunking input contract.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ChunkSourceKind {
    /// Non-empty `content.strip()` was chunked.
    Content,
    /// Empty content caused `title.strip()` to be chunked.
    TitleFallback,
}

/// Character and UTF-8 byte offsets into the selected original source string.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct ChunkSourceRange {
    /// Inclusive Python-character start.
    pub char_start: usize,
    /// Exclusive Python-character end.
    pub char_end: usize,
    /// Inclusive UTF-8 byte start.
    pub byte_start: usize,
    /// Exclusive UTF-8 byte end.
    pub byte_end: usize,
}

/// One ordered chunk preserving the current Python observable fields.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct ChunkRecord {
    /// Stable sequence in the document result.
    pub chunk_index: usize,
    /// Current leaf heading exactly as the Python implementation returns it.
    pub heading: Option<String>,
    /// Deterministic heading hierarchy derived from observed ATX levels.
    pub heading_path: Vec<String>,
    /// Exact Python-compatible chunk content.
    pub content: String,
    /// Whether content or title fallback supplied the chunk text.
    pub source_kind: ChunkSourceKind,
    /// Exact range of the trimmed chunk in the selected original source.
    pub source_range: ChunkSourceRange,
}

/// Stable document-local chunking failure category.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum ChunkingErrorCode {
    /// Output cardinality exceeded the bounded native contract.
    CapacityExceeded,
}

/// Structured failure for one document without aborting the rest of the batch.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct ChunkingFailure {
    /// Stable machine-readable error code.
    pub code: ChunkingErrorCode,
    /// Human-readable bounded diagnostic.
    pub message: String,
    /// Whether a smaller input or different policy can be retried.
    pub recoverable: bool,
}

/// One success or failure in request order.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum ChunkDocumentOutcome {
    /// Successful deterministic chunking.
    Success {
        /// Caller-owned identity.
        document_id: DocumentId,
        /// Caller-owned path identity.
        relative_path: RelativeVaultPath,
        /// Ordered chunks.
        chunks: Vec<ChunkRecord>,
    },
    /// Document-local bounded-capacity failure.
    Error {
        /// Caller-owned identity.
        document_id: DocumentId,
        /// Caller-owned path identity.
        relative_path: RelativeVaultPath,
        /// Structured failure details.
        error: ChunkingFailure,
    },
}

/// Coarse-grained result returned by one native chunking call.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct ChunkBatchResult {
    /// Python/Rust compute contract version.
    pub contract_version: u16,
    /// Chunking schema and algorithm version.
    pub chunking_version: u16,
    /// Policy actually applied.
    pub policy: ChunkPolicy,
    /// Results in request order.
    pub results: Vec<ChunkDocumentOutcome>,
}

/// Chunk every submitted document without I/O or persistence effects.
///
/// # Errors
///
/// Returns an error only when the repository-owned constant regex cannot be
/// compiled, which indicates a build-time invariant defect rather than user data.
pub fn chunk_batch(batch: ChunkBatch<'_>) -> Result<ChunkBatchResult, ChunkBatchError> {
    let heading_pattern = heading_regex()?;
    let policy = ChunkPolicy::new(batch.policy.max_chars, batch.policy.overlap_chars)?;
    let results = batch
        .documents
        .into_iter()
        .map(|document| chunk_document(document, policy, heading_pattern))
        .collect();
    Ok(ChunkBatchResult {
        contract_version: ComputeContractVersion::CURRENT.value(),
        chunking_version: MARKDOWN_CHUNKING_VERSION,
        policy,
        results,
    })
}

fn chunk_document(
    document: ChunkDocumentInput<'_>,
    policy: ChunkPolicy,
    heading_pattern: &Regex,
) -> ChunkDocumentOutcome {
    let ChunkDocumentInput {
        document_id,
        relative_path,
        title,
        content,
    } = document;
    match split_document(title, content, policy, heading_pattern, false) {
        Ok(chunks) => ChunkDocumentOutcome::Success {
            document_id,
            relative_path,
            chunks,
        },
        Err(error) => ChunkDocumentOutcome::Error {
            document_id,
            relative_path,
            error,
        },
    }
}

/// Read only the initial search hit, using the same section and overlap rules as indexing.
///
/// # Errors
/// Returns an error for an invalid policy, oversized document or unavailable pattern.
pub fn first_chunk(
    title: &str,
    content: &str,
    max_chars: usize,
) -> Result<Option<ChunkRecord>, ChunkBatchError> {
    validate_size(title, content, "shared-markdown-chunk")?;
    let policy = ChunkPolicy::new(max_chars, 0)?;
    let mut chunks = split_document(title, content, policy, heading_regex()?, true)
        .map_err(|error| ChunkBatchError::new(error.message))?;
    Ok(chunks.pop())
}

/// Count Python word runs without materializing a vector of matched strings.
///
/// # Errors
/// Returns an error if the built-in Unicode expression cannot be compiled.
pub fn count_word_tokens(text: &str) -> Result<usize, ChunkBatchError> {
    // Python 3.14 \w is letters, numbers and underscore, excluding combining marks.
    static WORDS: OnceLock<Result<Regex, regex::Error>> = OnceLock::new();
    let pattern = WORDS.get_or_init(|| Regex::new(r"[\p{L}\p{N}_]+"));
    pattern
        .as_ref()
        .map(|words| words.find_iter(text).count())
        .map_err(|error| ChunkBatchError::new(format!("invalid token regex: {error}")))
}

fn heading_regex() -> Result<&'static Regex, ChunkBatchError> {
    HEADING_PATTERN
        .get_or_init(|| Regex::new(HEADING_PATTERN_TEXT))
        .as_ref()
        .map_err(|error| ChunkBatchError::new(format!("invalid canonical heading regex: {error}")))
}

fn validate_size(title: &str, content: &str, id: &str) -> Result<(), ChunkBatchError> {
    if title.len().saturating_add(content.len()) > MAX_DOCUMENT_BYTES {
        return Err(ChunkBatchError::new(format!(
            "document {id} exceeds the {MAX_DOCUMENT_BYTES} byte chunking limit"
        )));
    }
    Ok(())
}

struct ChunkStream {
    policy: ChunkPolicy,
    kind: ChunkSourceKind,
    first_only: bool,
    chunks: Vec<ChunkRecord>,
}

fn split_document(
    title: &str,
    content: &str,
    policy: ChunkPolicy,
    heading_pattern: &Regex,
    first_only: bool,
) -> Result<Vec<ChunkRecord>, ChunkingFailure> {
    let (kind, original) = if trim_python_whitespace(content).is_empty() {
        (ChunkSourceKind::TitleFallback, title)
    } else {
        (ChunkSourceKind::Content, content)
    };
    let start = original.trim_start_matches(is_python_whitespace);
    let text = start.trim_end_matches(is_python_whitespace);
    let offset = original.len() - start.len();
    let mut stream = ChunkStream {
        policy,
        kind,
        first_only,
        chunks: Vec::new(),
    };
    let mut hierarchy = Vec::new();
    let mut from = 0;
    let mut char_start = original[..offset].chars().count();
    let mut headings = heading_pattern.captures_iter(text);
    loop {
        let next = headings.next();
        let end = next
            .as_ref()
            .and_then(|h| h.get(0))
            .map_or(text.len(), |m| m.start());
        let span = &text[from..end];
        if !span.is_empty() {
            let fallback = [title];
            let path = if hierarchy.is_empty() && !title.is_empty() {
                &fallback[..]
            } else {
                &hierarchy
            };
            stream.split_section(span, path, offset + from, char_start)?;
            if first_only && !stream.chunks.is_empty() {
                break;
            }
        }
        let Some(captures) = next else { break };
        let (_, [markers, heading]) = captures.extract::<2>();
        hierarchy.truncate(markers.len() - 1);
        hierarchy.push(trim_python_whitespace(heading));
        char_start += span.chars().count();
        from = end;
    }
    Ok(stream.chunks)
}

impl ChunkStream {
    fn split_section(
        &mut self,
        span: &str,
        path: &[&str],
        mut byte_start: usize,
        mut char_start: usize,
    ) -> Result<(), ChunkingFailure> {
        let mut rest = span.trim_end_matches(is_python_whitespace);
        let ascii = rest.is_ascii();
        while !rest.is_empty() {
            let end = preferred_chunk_end(rest, self.policy.max_chars, ascii);
            let window = &rest[..end];
            let start = window.trim_start_matches(is_python_whitespace);
            let content = start.trim_end_matches(is_python_whitespace);
            if !content.is_empty() {
                if self.chunks.len() >= MAX_CHUNKS_PER_DOCUMENT {
                    return Err(ChunkingFailure {
                        code: ChunkingErrorCode::CapacityExceeded,
                        message: format!(
                            "document exceeds the {MAX_CHUNKS_PER_DOCUMENT} chunk output limit"
                        ),
                        recoverable: true,
                    });
                }
                let left = window.len() - start.len();
                let first = char_start + window[..left].chars().count();
                self.chunks.push(ChunkRecord {
                    chunk_index: self.chunks.len(),
                    heading: Some(path.last().copied().unwrap_or_default().to_owned()),
                    heading_path: path.iter().map(|s| (*s).to_owned()).collect(),
                    content: content.to_owned(),
                    source_kind: self.kind,
                    source_range: ChunkSourceRange {
                        char_start: first,
                        char_end: first + content.chars().count(),
                        byte_start: byte_start + left,
                        byte_end: byte_start + left + content.len(),
                    },
                });
                if self.first_only {
                    break;
                }
            }
            if end == rest.len() {
                break;
            }
            // Seek the separator just before the overlap, advancing at least one scalar.
            let before = if ascii {
                end.saturating_sub(self.policy.overlap_chars.saturating_add(1))
            } else {
                let mut chars = window.chars();
                chars.nth_back(self.policy.overlap_chars);
                chars.as_str().len()
            };
            let advance = window[before..]
                .char_indices()
                .find(|(_, c)| is_python_whitespace(*c))
                .map_or(end, |(i, c)| before + i + c.len_utf8());
            char_start += window[..advance].chars().count();
            byte_start += advance;
            rest = &rest[advance..];
        }
        Ok(())
    }
}

fn preferred_chunk_end(text: &str, max_chars: usize, ascii: bool) -> usize {
    if max_chars >= text.len() {
        return text.len();
    }
    let half = max_chars / 2;
    let (start, end) = if ascii {
        (half, max_chars)
    } else {
        // Advance one UTF-8 iterator through both boundaries instead of rescanning.
        let mut rest = text.chars();
        if half > 0 {
            rest.nth(half - 1);
        }
        let start = text.len() - rest.as_str().len();
        rest.nth(max_chars - half - 1);
        if rest.as_str().is_empty() {
            return text.len();
        }
        (start, text.len() - rest.as_str().len())
    };
    for (separator, adjustment) in [("\n\n", 2), ("\n", 1), (". ", 1), (" ", 1)] {
        if let Some(index) = text[start..end].rfind(separator) {
            return start + index + adjustment;
        }
    }
    end
}

#[cfg(test)]
mod tests {
    use super::{ChunkBatch, ChunkDocumentInput, ChunkDocumentOutcome, ChunkPolicy, chunk_batch};
    use crate::document_analysis::{DocumentId, RelativeVaultPath};

    fn input<'text>(title: &'text str, content: &'text str) -> ChunkDocumentInput<'text> {
        let document_id = match DocumentId::new("case".to_owned()) {
            Ok(value) => value,
            Err(error) => unreachable!("valid identity rejected: {error}"),
        };
        let relative_path = match RelativeVaultPath::new("Contexts/Case.md".to_owned()) {
            Ok(value) => value,
            Err(error) => unreachable!("valid path rejected: {error}"),
        };
        match ChunkDocumentInput::new(document_id, relative_path, title, content) {
            Ok(value) => value,
            Err(error) => unreachable!("valid chunk input rejected: {error}"),
        }
    }

    fn chunks(
        title: &str,
        content: &str,
        max_chars: usize,
        overlap_chars: usize,
    ) -> Vec<super::ChunkRecord> {
        let policy = match ChunkPolicy::new(max_chars, overlap_chars) {
            Ok(value) => value,
            Err(error) => unreachable!("valid policy rejected: {error}"),
        };
        let batch = match ChunkBatch::new(policy, vec![input(title, content)]) {
            Ok(value) => value,
            Err(error) => unreachable!("valid batch rejected: {error}"),
        };
        let result = match chunk_batch(batch) {
            Ok(value) => value,
            Err(error) => unreachable!("chunking invariant failed: {error}"),
        };
        let mut outcomes = result.results.into_iter();
        let outcome = outcomes.next();
        assert!(outcomes.next().is_none());
        match outcome {
            Some(ChunkDocumentOutcome::Success { chunks, .. }) => chunks,
            Some(ChunkDocumentOutcome::Error { error, .. }) => {
                unreachable!("unexpected chunking failure: {}", error.message)
            }
            None => unreachable!("one input must produce one outcome"),
        }
    }

    #[test]
    fn preserves_current_leaf_heading_and_derives_hierarchy() {
        let result = chunks(
            "Decision log",
            "# Decision log\n\n## Summary\nUse local embeddings.\n\n### Evidence\nFastEmbed works locally.\n",
            1_400,
            160,
        );
        let headings = result
            .iter()
            .map(|chunk| chunk.heading.as_deref())
            .collect::<Vec<_>>();
        assert_eq!(
            headings,
            vec![Some("Decision log"), Some("Summary"), Some("Evidence")]
        );
        assert_eq!(
            result[2].heading_path,
            vec!["Decision log", "Summary", "Evidence"]
        );
    }
}
