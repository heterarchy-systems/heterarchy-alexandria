//! Deterministic application-side ranking over typed `PostgreSQL` retrieval candidates.
//!
//! `PostgreSQL` FTS/pgvector query execution, authorization/scope filtering, persistence, and
//! graph enrichment remain outside this module. The kernel only combines caller-ordered,
//! already-filtered candidates.

mod fusion;
mod stitching;
mod types;

pub use fusion::{
    BestRetrievalIndex, FusedRetrievalIndex, hybrid_candidate_limit, merge_hybrid_indices,
    rank_best_index_values,
};
pub use stitching::{StitchCandidateInput, StitchCandidatePlan, plan_stitched_chunks};
pub use types::{
    CandidateRepresentative, HYBRID_CANDIDATE_MULTIPLIER, MAX_HYBRID_CANDIDATE_LIMIT,
    RECIPROCAL_RANK_FUSION_CONSTANT, RetrievalKernelError, RetrievalKernelErrorCode, RetrievalLane,
    VECTOR_RECIPROCAL_RANK_WEIGHT,
};
