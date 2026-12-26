use serde::{Deserialize, Serialize};

use crate::context_reindex_manifest::ContextReindexManifestCandidate;

/// Version of the compile-plan contract and invalidation semantics.
pub const COMPILE_PLAN_VERSION: u16 = 3;

/// Deterministic compile policy supplied by the application boundary.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CompilePolicy {
    /// Maximum chunk content characters.
    pub chunk_max_chars: usize,
    /// Chunk overlap characters.
    pub chunk_overlap_chars: usize,
    /// Freshness key of the embedding model/policy the plan targets.
    pub embedding_fingerprint_key: String,
}

/// One analyzed current document submitted for planning.
#[derive(Debug, Clone, Deserialize)]
pub struct CompileDocumentInput {
    /// Vault-relative managed path.
    pub relative_path: String,
    /// Stable note identity from frontmatter.
    pub note_id: String,
    /// Note title.
    pub title: String,
    /// Alexandria note type tag.
    pub alexandria_type: String,
    /// Note lifecycle status used by graph authority filtering.
    pub status: String,
    /// Python-decoded aliases used by the graph link-name authority.
    pub aliases: Vec<String>,
    /// Hash of the raw source text.
    pub source_hash: String,
    /// Chunk content hashes in chunk-index order.
    pub chunk_hashes: Vec<String>,
    /// Extracted edge candidates.
    pub edges: Vec<CompileEdgeInput>,
    /// Manifest identity checked against every other managed note.
    pub manifest_candidate: Option<ContextReindexManifestCandidate>,
}

/// One extracted edge to resolve and diff.
#[derive(Debug, Clone, Deserialize)]
pub struct CompileEdgeInput {
    /// Canonical edge identifier.
    pub edge_id: String,
    /// Target note identity named by the source, when any.
    pub target_note_id: Option<String>,
    /// Target path text.
    pub target_path: String,
}

/// Current analyzed source snapshot submitted to [`super::compile_plan`].
#[derive(Debug, Clone, Deserialize)]
pub struct CurrentSourceSnapshot {
    /// Analyzed current documents (order-independent; sorted internally).
    pub documents: Vec<CompileDocumentInput>,
}

/// Previously compiled state of one document.
#[derive(Debug, Clone, Deserialize)]
pub struct PreviousDocumentState {
    /// Stable note identity.
    pub note_id: String,
    /// Vault-relative managed path.
    pub relative_path: String,
    /// Rust-computed raw source hash of the compiled content.
    pub source_hash: String,
    /// Chunk content hashes in chunk-index order.
    pub chunk_hashes: Vec<String>,
    /// Canonical edge identifiers of the compiled document.
    pub edge_ids: Vec<String>,
}

/// Previous compiled state used as the incremental diff baseline.
#[derive(Debug, Clone, Deserialize)]
pub struct PreviousCompilationSnapshot {
    /// Embedding freshness key the previous compile applied.
    pub embedding_fingerprint_key: String,
    /// Previously compiled documents (order-independent; sorted internally).
    pub documents: Vec<PreviousDocumentState>,
}

/// Document-level plan action.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum CompileDocumentAction {
    /// No previous compiled state exists.
    Added,
    /// Source hash differs from the previous compiled state.
    Updated,
    /// Content is unchanged; only embedding freshness requires work.
    EmbeddingOnly,
}

/// Chunk-level plan action.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum CompileChunkAction {
    /// Chunk does not exist in the previous compiled state.
    Add,
    /// Chunk content hash changed.
    Update,
    /// Chunk content hash is unchanged.
    Keep,
}

/// Edge-level plan action.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum CompileEdgeAction {
    /// Edge does not exist in the previous compiled state.
    Add,
    /// Edge is identical to the previous compiled state.
    Keep,
}

/// Edge target resolution outcome owned by the graph resolution authority.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum CompileEdgeResolution {
    /// Target note proven uniquely by id, exact path, or link name.
    Resolved,
    /// Target matches multiple healthy notes.
    Ambiguous,
    /// Target is absent from the healthy set.
    Missing,
}

/// Embedding invalidation reason.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum EmbeddingReason {
    /// New document produced new chunks.
    DocumentAdded,
    /// Chunk content hashes changed.
    ChunksChanged,
    /// Embedding model/policy freshness key changed.
    EmbeddingPolicyChanged,
    /// No embedding work is required.
    None,
}

/// Embedding work action.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum EmbeddingAction {
    /// Re-embed the listed chunk indexes.
    Reembed,
    /// No embedding work.
    None,
}

/// One chunk of an upsert plan with its diff action.
#[derive(Debug, Clone, Serialize)]
pub struct CompileChunkPlan {
    /// Chunk content hash.
    pub content_hash: String,
    /// Diff action against the previous compiled state.
    pub action: CompileChunkAction,
}

/// One edge of an upsert plan with its diff and resolution outcome.
#[derive(Debug, Clone, Serialize)]
pub struct CompileEdgePlan {
    /// Canonical edge identifier.
    pub edge_id: String,
    /// Diff action against the previous compiled state.
    pub action: CompileEdgeAction,
    /// Graph resolution authority outcome.
    pub resolution: CompileEdgeResolution,
    /// Resolved target note, set only for a resolved edge.
    pub target_note_id: Option<String>,
}

/// Embedding invalidation for one document.
#[derive(Debug, Clone, Serialize)]
pub struct EmbeddingDocumentDelta {
    /// Embedding work action.
    pub action: EmbeddingAction,
    /// Invalidation reason.
    pub reason: EmbeddingReason,
    /// Chunk indexes requiring re-embedding (empty means every chunk).
    pub chunk_indexes: Vec<usize>,
}

/// Plan for one added/changed/embedding-stale document.
#[derive(Debug, Clone, Serialize)]
pub struct CompileDocumentUpsert {
    /// Vault-relative managed path.
    pub relative_path: String,
    /// Stable note identity.
    pub note_id: String,
    /// Hash of the raw source text.
    pub source_hash: String,
    /// Diff action against the previous compiled state.
    pub action: CompileDocumentAction,
    /// Whether the manifest authority accepted this document for indexing.
    pub manifest_accepted: bool,
    /// Chunk plans in chunk-index order.
    pub chunks: Vec<CompileChunkPlan>,
    /// Edge plans in deterministic candidate order.
    pub edges: Vec<CompileEdgePlan>,
    /// Previous edge ids absent from the current candidates.
    pub removed_edge_ids: Vec<String>,
    /// Embedding invalidation for this document.
    pub embedding: EmbeddingDocumentDelta,
}

/// Plan for one document that vanished from the current snapshot.
#[derive(Debug, Clone, Serialize)]
pub struct CompileDocumentRemoval {
    /// Stable note identity of the removed document.
    pub note_id: String,
    /// Vault-relative managed path.
    pub relative_path: String,
}

/// One deterministic compile diagnostic (manifest authority output).
#[derive(Debug, Clone, Serialize)]
pub struct CompileDiagnostic {
    /// Candidate relative path.
    pub relative_path: String,
    /// Candidate context identity.
    pub context_id: String,
    /// Exact validator message (Python-compatible contract).
    pub message: String,
}

/// Typed deterministic plan produced by [`super::compile_plan`].
#[derive(Debug, Clone, Serialize)]
pub struct CompilePlan {
    /// Compile-plan contract version.
    pub contract_version: u16,
    /// Compile-plan semantics version.
    pub compiler_version: u16,
    /// Fingerprint of the compile policy.
    pub policy_version: String,
    /// Document upsert plans sorted by relative path.
    pub upserts: Vec<CompileDocumentUpsert>,
    /// Document removal plans sorted by relative path.
    pub removals: Vec<CompileDocumentRemoval>,
    /// Manifest diagnostics in validator order.
    pub diagnostics: Vec<CompileDiagnostic>,
    /// Deterministic fingerprint over the whole plan.
    pub plan_fingerprint: String,
}

/// Invalid compile input or an impossible plan invariant.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CompilePlanError {
    message: String,
}

impl CompilePlanError {
    pub(super) fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
        }
    }
}

impl std::fmt::Display for CompilePlanError {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(formatter, "{}", self.message)
    }
}

impl std::error::Error for CompilePlanError {}
