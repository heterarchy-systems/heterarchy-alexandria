//! Deterministic application-side ranking over typed `PostgreSQL` retrieval candidates.
//!
//! `PostgreSQL` FTS/pgvector query execution, authorization/scope filtering, persistence, and
//! graph enrichment remain outside this module. The kernel only combines caller-ordered,
//! already-filtered candidates.

mod fusion;
mod scoring;
mod stitching;
mod trace;
mod types;

pub use fusion::{
    BestRetrievalIndex, FusedRetrievalIndex, hybrid_candidate_limit, merge_hybrid_candidates,
    merge_hybrid_indices, merge_hybrid_indices_with_trace, rank_best_candidates,
    rank_best_index_values, rank_best_indices,
};
pub use scoring::cosine_similarity;
pub use stitching::{StitchCandidateInput, StitchCandidatePlan, plan_stitched_chunks};
pub use trace::RetrievalFusionTrace;
pub use types::{
    BestRetrievalCandidate, CandidateRepresentative, FusedRetrievalCandidate,
    HYBRID_CANDIDATE_MULTIPLIER, MAX_HYBRID_CANDIDATE_LIMIT, RECIPROCAL_RANK_FUSION_CONSTANT,
    RETRIEVAL_KERNEL_VERSION, RetrievalCandidate, RetrievalKernelError, RetrievalKernelErrorCode,
    RetrievalLane, RetrievalScoreInput, VECTOR_RECIPROCAL_RANK_WEIGHT,
};

#[cfg(test)]
mod tests {
    use super::{
        RetrievalCandidate, RetrievalLane, cosine_similarity, hybrid_candidate_limit,
        merge_hybrid_candidates, merge_hybrid_indices_with_trace, rank_best_candidates,
    };

    fn candidate(
        context_id: &str,
        score: f64,
        fts_score: Option<f64>,
        vector_score: Option<f64>,
        why_retrieved: &str,
    ) -> RetrievalCandidate {
        match RetrievalCandidate::new(
            context_id.to_owned(),
            score,
            fts_score,
            vector_score,
            why_retrieved.to_owned(),
        ) {
            Ok(value) => value,
            Err(error) => unreachable!("test candidate must be valid: {error}"),
        }
    }

    #[test]
    fn candidate_limit_matches_the_bounded_python_policy() {
        assert_eq!(hybrid_candidate_limit(0), 0);
        assert_eq!(hybrid_candidate_limit(1), 6);
        assert_eq!(hybrid_candidate_limit(5), 30);
        assert_eq!(hybrid_candidate_limit(20), 50);
        assert_eq!(hybrid_candidate_limit(usize::MAX), 50);
    }

    #[test]
    fn best_lane_fusion_prefers_vector_without_double_counting() {
        let fused = match merge_hybrid_candidates(
            &[candidate("noise", 0.1, Some(0.1), None, "lexical")],
            &[
                candidate("semantic", 0.99, None, Some(0.99), "semantic"),
                candidate("noise", 0.95, None, Some(0.95), "vector noise"),
            ],
            2,
        ) {
            Ok(value) => value,
            Err(error) => unreachable!("valid fusion failed: {error}"),
        };
        assert_eq!(fused[0].context_id, "semantic");
        assert_eq!(fused[0].representative.lane, RetrievalLane::Vector);
        assert_eq!(fused[1].context_id, "noise");
        assert_eq!(fused[1].representative.lane, RetrievalLane::Fts);
        assert!(fused[0].score > fused[1].score);
        let expected_semantic: f64 = (1.0 / 61.0) * 1.01;
        let expected_noise: f64 = 1.0 / 61.0;
        assert_eq!(fused[0].score.to_bits(), expected_semantic.to_bits());
        assert_eq!(fused[1].score.to_bits(), expected_noise.to_bits());
    }

    #[test]
    fn duplicate_lane_rows_consume_rank_but_keep_first_evidence() {
        let fused = match merge_hybrid_candidates(
            &[
                candidate("alpha", 0.8, Some(0.8), None, "first"),
                candidate("alpha", 0.99, Some(0.99), None, "duplicate"),
                candidate("beta", 0.7, Some(0.7), None, "third"),
            ],
            &[],
            5,
        ) {
            Ok(value) => value,
            Err(error) => unreachable!("valid fusion failed: {error}"),
        };
        assert_eq!(fused[0].why_retrieved, "first");
        assert_eq!(fused[1].representative.lane_index, 2);
    }

    #[test]
    fn hybrid_fusion_trace_reports_duplicates_cross_lane_and_representatives() {
        let fts = ["alpha", "alpha", "beta"];
        let vector = ["beta", "gamma", "gamma"];
        let (results, trace) = match merge_hybrid_indices_with_trace(&fts, &vector, 2) {
            Ok(value) => value,
            Err(error) => unreachable!("valid traced fusion failed: {error}"),
        };

        assert_eq!(results.len(), 2);
        assert_eq!(trace.fts_input_count, 3);
        assert_eq!(trace.vector_input_count, 3);
        assert_eq!(trace.fts_unique_count, 2);
        assert_eq!(trace.vector_unique_count, 2);
        assert_eq!(trace.fts_duplicate_count, 1);
        assert_eq!(trace.vector_duplicate_count, 1);
        assert_eq!(trace.fused_candidate_count, 3);
        assert_eq!(trace.cross_lane_count, 1);
        assert_eq!(trace.returned_count, 2);
        assert_eq!(
            trace.representative_fts_count + trace.representative_vector_count,
            trace.returned_count
        );
    }

    #[test]
    fn best_match_dedup_keeps_first_equal_score_and_stable_ties() {
        let ranked = match rank_best_candidates(
            &[
                candidate("beta", 0.8, Some(0.8), None, "beta"),
                candidate("alpha", 0.8, Some(0.8), None, "alpha first"),
                candidate("alpha", 0.8, Some(0.8), None, "alpha second"),
            ],
            5,
        ) {
            Ok(value) => value,
            Err(error) => unreachable!("valid best-match ranking failed: {error}"),
        };
        assert_eq!(ranked[0].context_id, "beta");
        assert_eq!(ranked[1].candidate_index, 1);
    }

    #[test]
    fn cosine_similarity_matches_python_vector_edges() {
        assert_eq!(
            cosine_similarity(&[1.0, 0.0], &[1.0, 0.0]).to_bits(),
            1.0_f64.to_bits()
        );
        assert_eq!(
            cosine_similarity(&[1.0, 0.0], &[0.0, 1.0]).to_bits(),
            0.0_f64.to_bits()
        );
        assert_eq!(
            cosine_similarity(&[0.0, 0.0], &[1.0, 1.0]).to_bits(),
            0.0_f64.to_bits()
        );
        assert_eq!(
            cosine_similarity(&[1.0], &[1.0, 0.0]).to_bits(),
            0.0_f64.to_bits()
        );
    }
}
