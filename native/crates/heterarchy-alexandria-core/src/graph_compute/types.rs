//! Shared data contracts, validation bounds, and error types for graph compute.

use std::error::Error;
use std::fmt::{Display, Formatter};

use serde::{Deserialize, Serialize};

use crate::document_analysis::{DocumentId, RelativeVaultPath};

/// Version of the graph compute schema and deterministic algorithms.
pub const GRAPH_COMPUTE_VERSION: u16 = 2;

/// Highest accepted note count, also enforced while decoding.
pub const MAX_SOURCE_NOTES: usize = 2_000_000;
/// Highest accepted edge count, also enforced while decoding.
pub const MAX_SOURCE_EDGES: usize = 8_000_000;
pub(super) const MAX_REQUESTS: usize = 100_000;
const MAX_TRAVERSAL_DEPTH: usize = 1_024;
pub(super) const MAX_TRAVERSAL_RESULTS: usize = 1_000_000;
pub(super) const MAX_SELECTED_GRAPH_CANDIDATES: usize = 1_024;

/// Current relational-index status supplied by the Python effect boundary.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GraphIndexStatus {
    /// Healthy indexed source row eligible for projection.
    Indexed,
    /// Source row is stale and excluded from the current projection.
    Stale,
    /// Source row failed indexing and emits a projection issue.
    Error,
}

/// One source note loaded by Python from the current relational index.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GraphSourceNote {
    /// Stable note identity.
    pub note_id: DocumentId,
    /// Vault-relative note path.
    pub relative_path: RelativeVaultPath,
    /// Alexandria note type string validated by Python.
    pub alexandria_type: String,
    /// Current display title.
    pub title: String,
    /// Current lifecycle status.
    pub status: String,
    /// Optional project identity.
    pub project: Option<String>,
    /// Explicit aliases already decoded from typed frontmatter.
    pub aliases: Vec<String>,
    /// Relational-index status.
    pub index_status: GraphIndexStatus,
}

/// One indexed graph edge loaded by Python without moving persistence authority.
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct GraphSourceEdge {
    /// Stable edge identity.
    pub edge_id: String,
    /// Source note identity.
    pub source_note_id: String,
    /// Source path recorded by the current edge row.
    pub source_path: String,
    /// Optional already-resolved target identity.
    pub target_note_id: Option<String>,
    /// Target path or unresolved link name.
    pub target_path: String,
    /// Relation string validated by Python.
    pub relation: String,
    /// Current edge confidence.
    pub confidence: f64,
    /// Edge provenance string validated by Python.
    pub source_kind: String,
}

/// Projected healthy graph node.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct GraphProjectionNode {
    /// Stable note identity.
    pub note_id: String,
    /// Canonical healthy source path.
    pub relative_path: String,
    /// Alexandria note type.
    pub alexandria_type: String,
    /// Display title.
    pub title: String,
    /// Lifecycle status.
    pub status: String,
    /// Optional project identity.
    pub project: Option<String>,
}

/// Projected edge whose endpoints both resolve to healthy nodes.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct GraphProjectionEdge {
    /// Stable edge identity.
    pub edge_id: String,
    /// Resolved source note identity.
    pub source_note_id: String,
    /// Canonical source path.
    pub source_path: String,
    /// Resolved target note identity.
    pub target_note_id: String,
    /// Canonical target path.
    pub target_path: String,
    /// Relation string.
    pub relation: String,
    /// Current confidence.
    pub confidence: f64,
    /// Current provenance string.
    pub source_kind: String,
}

/// One immutable projected graph snapshot.
#[derive(Debug, Clone, PartialEq, Serialize, Default)]
pub struct GraphProjection {
    /// Nodes ordered by stable note identity.
    pub nodes: Vec<GraphProjectionNode>,
    /// Edges ordered by stable edge identity.
    pub edges: Vec<GraphProjectionEdge>,
}

/// Current non-fatal projection issue code.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum GraphProjectionIssueCode {
    /// Source note has an index error.
    IndexError,
    /// Edge target is absent from the healthy source set.
    MissingTargetNote,
    /// Edge link name resolves to multiple healthy notes.
    AmbiguousTargetNote,
}

impl GraphProjectionIssueCode {
    pub(super) const fn as_str(self) -> &'static str {
        match self {
            Self::IndexError => "index_error",
            Self::MissingTargetNote => "missing_target_note",
            Self::AmbiguousTargetNote => "ambiguous_target_note",
        }
    }
}

/// Discriminated issue kind tying each diagnostic code to its required coordinates.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum GraphProjectionIssueKind {
    /// Source note has an index error.
    IndexError {
        /// Failing source note identity.
        note_id: String,
    },
    /// Edge target is absent from the healthy source set.
    MissingTargetNote {
        /// Source note owning the unresolved edge.
        source_note_id: String,
        /// Unresolved edge identity.
        edge_id: String,
    },
    /// Edge link name resolves to multiple healthy notes.
    AmbiguousTargetNote {
        /// Source note owning the ambiguous edge.
        source_note_id: String,
        /// Ambiguous edge identity.
        edge_id: String,
    },
}

impl GraphProjectionIssueKind {
    /// Return the stable issue code matching this variant.
    #[must_use]
    pub const fn code(&self) -> GraphProjectionIssueCode {
        match self {
            Self::IndexError { .. } => GraphProjectionIssueCode::IndexError,
            Self::MissingTargetNote { .. } => GraphProjectionIssueCode::MissingTargetNote,
            Self::AmbiguousTargetNote { .. } => GraphProjectionIssueCode::AmbiguousTargetNote,
        }
    }

    pub(super) fn note_id(&self) -> &str {
        match self {
            Self::IndexError { note_id } => note_id.as_str(),
            Self::MissingTargetNote { source_note_id, .. }
            | Self::AmbiguousTargetNote { source_note_id, .. } => source_note_id.as_str(),
        }
    }

    pub(super) fn edge_id(&self) -> Option<&str> {
        match self {
            Self::IndexError { .. } => None,
            Self::MissingTargetNote { edge_id, .. } | Self::AmbiguousTargetNote { edge_id, .. } => {
                Some(edge_id.as_str())
            }
        }
    }
}

/// One non-fatal issue from pure projection planning.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GraphProjectionIssue {
    /// Discriminated code and required note/edge coordinates.
    pub kind: GraphProjectionIssueKind,
    /// Relevant path.
    pub relative_path: String,
    /// Compatibility-preserving detail.
    pub detail: String,
}

impl GraphProjectionIssue {
    /// Return the stable issue code for this diagnostic.
    #[must_use]
    pub const fn code(&self) -> GraphProjectionIssueCode {
        self.kind.code()
    }
}

impl Serialize for GraphProjectionIssue {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: serde::Serializer,
    {
        #[derive(Serialize)]
        struct Wire<'a> {
            code: GraphProjectionIssueCode,
            relative_path: &'a str,
            note_id: &'a str,
            edge_id: Option<&'a str>,
            detail: &'a str,
        }
        Wire {
            code: self.kind.code(),
            relative_path: &self.relative_path,
            note_id: self.kind.note_id(),
            edge_id: self.kind.edge_id(),
            detail: &self.detail,
        }
        .serialize(serializer)
    }
}

/// Current source-builder counts.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct GraphProjectionMetrics {
    /// Notes plus edges inspected.
    pub scanned: usize,
    /// Projected nodes plus edges.
    pub indexed: usize,
    /// Reserved update count; current full rebuilds report zero.
    pub updated: usize,
    /// Inputs not present in the projected graph.
    pub skipped: usize,
    /// Non-fatal issue count.
    pub errors: usize,
}

/// Direction for one bounded traversal request.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum TraversalDirection {
    /// Follow source to target.
    Outgoing,
    /// Follow target to source.
    Incoming,
    /// Traverse either direction.
    Both,
}

/// One explicit bounded traversal query over the computed projection.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GraphTraversalRequest {
    /// Caller-owned correlation identity.
    pub request_id: String,
    /// Starting note identity.
    pub start_note_id: String,
    /// Direction to traverse.
    pub direction: TraversalDirection,
    /// Optional relation allow-list; empty means all relations.
    pub relations: Vec<String>,
    /// Maximum number of edge hops.
    pub max_depth: usize,
    /// Maximum returned nodes including the start node.
    pub max_results: usize,
}

impl GraphTraversalRequest {
    /// Validate one bounded traversal request.
    ///
    /// # Errors
    ///
    /// Returns an error when identifiers are blank or bounds exceed the native contract.
    pub fn validate(&self) -> Result<(), GraphComputeError> {
        validate_non_blank("traversal request_id", &self.request_id)?;
        validate_non_blank("traversal start_note_id", &self.start_note_id)?;
        validate_bounds(self.max_depth, self.max_results)
    }
}

fn validate_bounds(max_depth: usize, max_results: usize) -> Result<(), GraphComputeError> {
    if max_depth > MAX_TRAVERSAL_DEPTH {
        return Err(GraphComputeError::new(format!(
            "max_depth exceeds the {MAX_TRAVERSAL_DEPTH} hop limit"
        )));
    }
    if max_results == 0 || max_results > MAX_TRAVERSAL_RESULTS {
        return Err(GraphComputeError::new(format!(
            "max_results must be between 1 and {MAX_TRAVERSAL_RESULTS}"
        )));
    }
    Ok(())
}

/// Complete coarse-grained graph compute input.
#[derive(Debug, Clone, PartialEq)]
pub struct GraphComputeRequest {
    pub(super) source_notes: Vec<GraphSourceNote>,
    pub(super) source_edges: Vec<GraphSourceEdge>,
}

impl GraphComputeRequest {
    /// Construct and validate one bounded graph compute request.
    ///
    /// # Errors
    ///
    /// Returns an error when source cardinality, identifiers, or confidences are invalid.
    pub fn new(
        source_notes: Vec<GraphSourceNote>,
        source_edges: Vec<GraphSourceEdge>,
    ) -> Result<Self, GraphComputeError> {
        if source_notes.len() > MAX_SOURCE_NOTES {
            return Err(GraphComputeError::new(format!(
                "source note count exceeds the {MAX_SOURCE_NOTES} item limit"
            )));
        }
        if source_edges.len() > MAX_SOURCE_EDGES {
            return Err(GraphComputeError::new(format!(
                "source edge count exceeds the {MAX_SOURCE_EDGES} item limit"
            )));
        }
        validate_source(&source_notes, &source_edges)?;
        Ok(Self {
            source_notes,
            source_edges,
        })
    }
}

fn validate_source(
    notes: &[GraphSourceNote],
    edges: &[GraphSourceEdge],
) -> Result<(), GraphComputeError> {
    for note in notes {
        validate_non_blank("note_id", note.note_id.as_str())?;
        validate_non_blank("relative_path", note.relative_path.as_str())?;
    }
    for edge in edges {
        for (name, value) in [
            ("edge_id", edge.edge_id.as_str()),
            ("source_note_id", edge.source_note_id.as_str()),
            ("target_path", edge.target_path.as_str()),
            ("relation", edge.relation.as_str()),
            ("source_kind", edge.source_kind.as_str()),
        ] {
            validate_non_blank(name, value)?;
        }
        if !edge.confidence.is_finite() {
            return Err(GraphComputeError::new(format!(
                "edge {} confidence must be finite",
                edge.edge_id
            )));
        }
    }
    Ok(())
}

pub(super) fn validate_non_blank(name: &str, value: &str) -> Result<(), GraphComputeError> {
    if value.trim().is_empty() {
        return Err(GraphComputeError::new(format!("{name} must not be blank")));
    }
    Ok(())
}

/// Invalid input or an impossible graph-compute invariant.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GraphComputeError {
    message: String,
}

impl GraphComputeError {
    pub(crate) fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
        }
    }
}

impl Display for GraphComputeError {
    fn fmt(&self, formatter: &mut Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(&self.message)
    }
}

impl Error for GraphComputeError {}

/// One node discovered by bounded breadth-first traversal.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct GraphTraversalVisit {
    /// Node identity.
    pub note_id: String,
    /// Minimum hop distance from the start node.
    pub depth: usize,
}

/// Result for one bounded traversal request.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct GraphTraversalResult {
    /// Caller-owned correlation identity.
    pub request_id: String,
    /// Starting note identity.
    pub start_note_id: String,
    /// Whether the start node existed in the projected graph.
    pub start_found: bool,
    /// Stable breadth-first visits including the start node when found.
    pub visits: Vec<GraphTraversalVisit>,
    /// Whether depth or result bounds prevented full expansion.
    pub truncated: bool,
}

/// One Rust-owned shortest-path hop supporting a selected retrieval candidate.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct GraphCandidatePathHop {
    /// Stable projected edge identity used for this hop.
    pub edge_id: String,
    /// Traversal predecessor note identity.
    pub source_note_id: String,
    /// Note identity reached by this hop.
    pub target_note_id: String,
    /// Projected relation followed by this hop.
    pub relation: String,
    /// Actual traversal direction relative to the predecessor note.
    pub direction: TraversalDirection,
    /// Cumulative hop distance from the selected seed after this edge.
    pub depth: usize,
}

/// One bounded graph candidate selected from traversal evidence.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct GraphSelectedCandidate {
    /// Selected projected note identity.
    pub note_id: String,
    /// Minimum traversal distance from any seed.
    pub min_depth: usize,
    /// Number of seed traversals that reached this note.
    pub seed_support: usize,
    /// Shared normalized character trigrams between query and projected title.
    pub shared_title_trigrams: usize,
    /// Union size used for deterministic title-trigram similarity ordering.
    pub title_trigram_union: usize,
    /// Rust-owned shortest path from the deterministic selected seed to this candidate.
    pub path_hops: Vec<GraphCandidatePathHop>,
}

/// Query/title relevance evidence for one caller-supplied projected note.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct GraphTitleRelevance {
    /// Projected note identity.
    pub note_id: String,
    /// Shared normalized character trigrams between query and projected title.
    pub shared_title_trigrams: usize,
    /// Union size used for deterministic title-trigram similarity comparison.
    pub title_trigram_union: usize,
}

/// Traversal trace plus bounded relevance-selected graph candidates.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct GraphCandidateSelection {
    /// Underlying deterministic traversal results used for candidate discovery.
    pub traversals: Vec<GraphTraversalResult>,
    /// Selected candidates ordered by title relevance, graph distance, and support.
    pub candidates: Vec<GraphSelectedCandidate>,
    /// Title-relevance evidence for caller-supplied primary note identities.
    pub primary_title_relevance: Vec<GraphTitleRelevance>,
}

/// Complete graph compute response.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct GraphComputeResult {
    /// Python/Rust compute contract version.
    pub contract_version: u16,
    /// Graph compute schema and algorithm version.
    pub graph_compute_version: u16,
    /// Current healthy projection.
    pub projection: GraphProjection,
    /// Non-fatal current projection issues in stable order.
    pub issues: Vec<GraphProjectionIssue>,
    /// Current source-builder counts.
    pub metrics: GraphProjectionMetrics,
}
