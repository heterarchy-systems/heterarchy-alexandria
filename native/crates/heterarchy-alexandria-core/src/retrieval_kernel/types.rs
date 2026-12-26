//! Shared data contracts, validation bounds, and error types for the retrieval kernel.

use std::error::Error;
use std::fmt::{Display, Formatter};

/// Number of candidates gathered per requested hybrid result before fusion.
pub const HYBRID_CANDIDATE_MULTIPLIER: usize = 6;
/// Maximum candidates gathered from either `PostgreSQL` retrieval lane.
pub const MAX_HYBRID_CANDIDATE_LIMIT: usize = 50;
/// Standard reciprocal-rank denominator offset used by the Python authority.
pub const RECIPROCAL_RANK_FUSION_CONSTANT: u32 = 60;
/// Minimal semantic-lane preference for otherwise equal lane ranks.
pub const VECTOR_RECIPROCAL_RANK_WEIGHT: f64 = 1.01;

const MAX_LANE_CANDIDATES: usize = 1_000_000;
const MAX_CONTEXT_ID_BYTES: usize = 4_096;

/// Candidate lane from which one representative match originated.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RetrievalLane {
    /// `PostgreSQL` full-text-search lane.
    Fts,
    /// `PostgreSQL` vector-similarity lane.
    Vector,
}

/// Explicit representative position in the caller-provided retrieval lanes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct CandidateRepresentative {
    /// Source lane.
    pub lane: RetrievalLane,
    /// Zero-based position in that source lane, including skipped duplicate rows.
    pub lane_index: usize,
}

/// Stable typed failure category for retrieval-kernel input validation.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RetrievalKernelErrorCode {
    /// Invalid candidate identity, explanation, limit, or numeric input.
    InvalidInput,
    /// Caller-provided candidate cardinality exceeds the safety bound.
    CandidateLimitExceeded,
}

/// Structured non-secret retrieval-kernel failure.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RetrievalKernelError {
    /// Stable machine-readable category.
    pub code: RetrievalKernelErrorCode,
    /// Sanitized diagnostic message.
    pub message: String,
}

impl RetrievalKernelError {
    pub(super) fn invalid_input(message: impl Into<String>) -> Self {
        Self {
            code: RetrievalKernelErrorCode::InvalidInput,
            message: message.into(),
        }
    }

    pub(super) fn candidate_limit(lane: RetrievalLane, candidate_count: usize) -> Self {
        Self {
            code: RetrievalKernelErrorCode::CandidateLimitExceeded,
            message: format!(
                "{lane:?} candidate count {candidate_count} exceeds the {MAX_LANE_CANDIDATES} item limit"
            ),
        }
    }
}

impl Display for RetrievalKernelError {
    fn fmt(&self, formatter: &mut Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(&self.message)
    }
}

impl Error for RetrievalKernelError {}

pub(super) fn validate_lane_count(
    lane: RetrievalLane,
    candidate_count: usize,
) -> Result<(), RetrievalKernelError> {
    if candidate_count > MAX_LANE_CANDIDATES {
        return Err(RetrievalKernelError::candidate_limit(lane, candidate_count));
    }
    Ok(())
}

pub(super) fn validate_context_id(context_id: &str) -> Result<(), RetrievalKernelError> {
    if context_id.trim().is_empty() {
        return Err(RetrievalKernelError::invalid_input(
            "context_id must not be blank",
        ));
    }
    if context_id.len() > MAX_CONTEXT_ID_BYTES {
        return Err(RetrievalKernelError::invalid_input(format!(
            "context_id exceeds the {MAX_CONTEXT_ID_BYTES} byte limit"
        )));
    }
    if context_id.contains('\0') {
        return Err(RetrievalKernelError::invalid_input(
            "context_id must not contain a null byte",
        ));
    }
    Ok(())
}

pub(super) fn validate_finite(field_name: &str, value: f64) -> Result<(), RetrievalKernelError> {
    if !value.is_finite() {
        return Err(RetrievalKernelError::invalid_input(format!(
            "{field_name} must be finite"
        )));
    }
    Ok(())
}
