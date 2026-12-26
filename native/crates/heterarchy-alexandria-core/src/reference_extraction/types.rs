use std::error::Error;
use std::fmt::{Display, Formatter};

use serde::Serialize;

use crate::document_analysis::{DocumentId, RelativeVaultPath};
use crate::text_compat::trim_python_whitespace;

/// Version of the reference-extraction schema and compatibility algorithm.
pub const REFERENCE_EXTRACTION_VERSION: u16 = 1;

const MAX_DOCUMENTS_PER_BATCH: usize = 4_096;
const MAX_DOCUMENT_BYTES: usize = 16 * 1024 * 1024;
const MAX_BATCH_BYTES: usize = 128 * 1024 * 1024;
const MAX_FRONTMATTER_EDGES_PER_DOCUMENT: usize = 100_000;
pub(super) const MAX_REFERENCES_PER_DOCUMENT: usize = 1_000_000;

/// Discriminated frontmatter edge target preventing empty target pairs.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum FrontmatterTarget {
    /// Vault-relative or linkable target path only.
    Path(String),
    /// Resolved note identity only (reported explicitly rather than dropped).
    NoteId(String),
    /// Both target path and already-resolved note identity.
    Both {
        /// Target path text.
        path: String,
        /// Target note identity.
        note_id: String,
    },
}

/// One Python-policy-resolved frontmatter relation submitted for normalization and dedup.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FrontmatterEdgeInput {
    pub(super) target: FrontmatterTarget,
    pub(super) relation: String,
    pub(super) source_field: String,
}

impl FrontmatterEdgeInput {
    /// Create one explicit policy-tagged frontmatter relation candidate.
    ///
    /// # Errors
    ///
    /// Returns an error when both target coordinates are absent or relation/source-field identity is blank.
    pub fn new(
        target_path: Option<String>,
        target_note_id: Option<String>,
        relation: String,
        source_field: String,
    ) -> Result<Self, ReferenceBatchError> {
        let target = match (target_path, target_note_id) {
            (Some(path), Some(note_id)) => FrontmatterTarget::Both { path, note_id },
            (Some(path), None) => FrontmatterTarget::Path(path),
            (None, Some(note_id)) => FrontmatterTarget::NoteId(note_id),
            (None, None) => {
                return Err(ReferenceBatchError::new(
                    "frontmatter edge must specify target_path or target_note_id",
                ));
            }
        };
        if trim_python_whitespace(&relation).is_empty() {
            return Err(ReferenceBatchError::new(
                "frontmatter relation must not be blank",
            ));
        }
        if trim_python_whitespace(&source_field).is_empty() {
            return Err(ReferenceBatchError::new(
                "frontmatter source field must not be blank",
            ));
        }
        Ok(Self {
            target,
            relation,
            source_field,
        })
    }
}

/// One already-read note submitted for coarse-grained reference extraction.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReferenceDocumentInput {
    pub(super) note_id: DocumentId,
    pub(super) relative_path: RelativeVaultPath,
    pub(super) alexandria_root: String,
    pub(super) body: String,
    pub(super) frontmatter_edges: Vec<FrontmatterEdgeInput>,
}

impl ReferenceDocumentInput {
    /// Create one bounded reference-extraction input.
    ///
    /// # Errors
    ///
    /// Returns an error when the body or explicit candidate set exceeds bounds.
    pub fn new(
        note_id: DocumentId,
        relative_path: RelativeVaultPath,
        alexandria_root: String,
        body: String,
        frontmatter_edges: Vec<FrontmatterEdgeInput>,
    ) -> Result<Self, ReferenceBatchError> {
        if body.len() > MAX_DOCUMENT_BYTES {
            return Err(ReferenceBatchError::new(format!(
                "document {} exceeds the {MAX_DOCUMENT_BYTES} byte reference limit",
                note_id.as_str()
            )));
        }
        if frontmatter_edges.len() > MAX_FRONTMATTER_EDGES_PER_DOCUMENT {
            return Err(ReferenceBatchError::new(format!(
                "document {} exceeds the {MAX_FRONTMATTER_EDGES_PER_DOCUMENT} frontmatter edge limit",
                note_id.as_str()
            )));
        }
        Ok(Self {
            note_id,
            relative_path,
            alexandria_root,
            body,
            frontmatter_edges,
        })
    }
}

/// Coarse-grained batch submitted to the pure Rust extraction core.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReferenceBatch {
    pub(super) documents: Vec<ReferenceDocumentInput>,
}

impl ReferenceBatch {
    /// Validate batch cardinality and aggregate body bytes.
    ///
    /// # Errors
    ///
    /// Returns an error when deterministic safety bounds are exceeded.
    pub fn new(documents: Vec<ReferenceDocumentInput>) -> Result<Self, ReferenceBatchError> {
        if documents.len() > MAX_DOCUMENTS_PER_BATCH {
            return Err(ReferenceBatchError::new(format!(
                "reference batch exceeds the {MAX_DOCUMENTS_PER_BATCH} item limit"
            )));
        }
        let total_bytes = documents.iter().try_fold(0_usize, |total, document| {
            total
                .checked_add(document.body.len())
                .ok_or_else(|| ReferenceBatchError::new("reference batch byte count overflow"))
        })?;
        if total_bytes > MAX_BATCH_BYTES {
            return Err(ReferenceBatchError::new(format!(
                "reference batch exceeds the {MAX_BATCH_BYTES} byte limit"
            )));
        }
        Ok(Self { documents })
    }
}

/// Invalid input or an impossible extraction invariant.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReferenceBatchError {
    message: String,
}

impl ReferenceBatchError {
    pub(super) fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
        }
    }
}

impl Display for ReferenceBatchError {
    fn fmt(&self, formatter: &mut Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(&self.message)
    }
}

impl Error for ReferenceBatchError {}

/// Rendered Obsidian reference syntax.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ReferenceKind {
    /// `[[...]]` syntax.
    Wikilink,
    /// `![[...]]` syntax, which the current graph contract also treats as a wikilink edge.
    Embed,
}

/// Character and byte offsets into the original Markdown body.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct ReferenceSourceRange {
    /// Inclusive Python-character start.
    pub char_start: usize,
    /// Exclusive Python-character end.
    pub char_end: usize,
    /// Inclusive UTF-8 byte start.
    pub byte_start: usize,
    /// Exclusive UTF-8 byte end.
    pub byte_end: usize,
}

/// One syntactic reference candidate in source order.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct ReferenceCandidate {
    /// Stable source-order sequence.
    pub reference_index: usize,
    /// Wikilink or embed syntax.
    pub kind: ReferenceKind,
    /// Visible syntax after current comment/code filtering.
    pub raw_syntax: String,
    /// Raw target capture before target normalization.
    pub target_text: String,
    /// Optional heading fragment.
    pub heading: Option<String>,
    /// Optional display alias.
    pub alias: Option<String>,
    /// Normalized target path when accepted by the current path contract.
    pub normalized_target_path: Option<String>,
    /// Range covering the source syntax in the original body.
    pub source_range: ReferenceSourceRange,
}

/// Candidate edge source type preserved from the current graph contract.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum EdgeSourceKind {
    /// Explicit frontmatter relation input.
    Frontmatter,
    /// Rendered body wikilink or embed.
    Wikilink,
}

/// One deterministic edge candidate before target lookup or persistence.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct EdgeCandidate {
    /// Source note identity.
    pub source_note_id: String,
    /// Source note path.
    pub source_path: String,
    /// Optional already-known target note identity.
    pub target_note_id: Option<String>,
    /// Normalized target note path.
    pub target_path: String,
    /// Python-policy-selected relation name.
    pub relation: String,
    /// Frontmatter or body source.
    pub source_kind: EdgeSourceKind,
    /// Current compatibility confidence.
    pub confidence: f64,
    /// Canonical SHA-256 edge identifier.
    pub edge_id: String,
    /// Exact current material used by the canonical SHA-256 edge identifier.
    pub identity_material: String,
    /// Source reference sequence for body edges.
    pub reference_index: Option<usize>,
}

/// Stable warning category for syntactic references rejected as note targets.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum ExtractionWarningCode {
    /// Target syntax is external, empty, absolute, traversing, or fragment-only.
    RejectedTarget,
}

/// Discriminated origin for a non-fatal extraction warning.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum WarningLocation {
    /// Rendered Markdown body syntax span.
    BodySyntax(ReferenceSourceRange),
    /// Explicit frontmatter source field.
    FrontmatterField(String),
}

/// Non-fatal extraction warning.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ExtractionWarning {
    /// Stable warning code.
    pub code: ExtractionWarningCode,
    /// Bounded diagnostic.
    pub message: String,
    /// Typed body-range or frontmatter-field warning location.
    pub location: WarningLocation,
}

impl Serialize for ExtractionWarning {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: serde::Serializer,
    {
        #[derive(Serialize)]
        struct Wire<'a> {
            code: ExtractionWarningCode,
            message: &'a str,
            source_range: Option<ReferenceSourceRange>,
            source_field: Option<&'a str>,
        }
        let (source_range, source_field) = match &self.location {
            WarningLocation::BodySyntax(range) => (Some(*range), None),
            WarningLocation::FrontmatterField(field) => (None, Some(field.as_str())),
        };
        Wire {
            code: self.code,
            message: &self.message,
            source_range,
            source_field,
        }
        .serialize(serializer)
    }
}

/// One complete deterministic extraction result.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct ReferenceDocumentResult {
    /// Caller-owned note identity.
    pub note_id: DocumentId,
    /// Caller-owned source path.
    pub relative_path: RelativeVaultPath,
    /// Syntactic references in encounter order.
    pub references: Vec<ReferenceCandidate>,
    /// Deduplicated edge candidates in current Python order.
    pub edges: Vec<EdgeCandidate>,
    /// Rejected-target diagnostics.
    pub warnings: Vec<ExtractionWarning>,
}

/// Coarse-grained extraction response.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct ReferenceBatchResult {
    /// Python/Rust compute contract version.
    pub contract_version: u16,
    /// Reference-extraction schema and algorithm version.
    pub extraction_version: u16,
    /// Results in request order.
    pub results: Vec<ReferenceDocumentResult>,
}
