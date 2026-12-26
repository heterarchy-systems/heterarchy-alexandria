use std::collections::{HashMap, HashSet};

use super::types::{
    CandidateRepresentative, HYBRID_CANDIDATE_MULTIPLIER, MAX_HYBRID_CANDIDATE_LIMIT,
    RECIPROCAL_RANK_FUSION_CONSTANT, RetrievalKernelError, RetrievalLane,
    VECTOR_RECIPROCAL_RANK_WEIGHT, validate_context_id, validate_finite, validate_lane_count,
};

/// Compact fusion result that lets Python retain heavyweight candidate objects.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct FusedRetrievalIndex {
    /// Representative lane and lane-local index.
    pub representative: CandidateRepresentative,
    /// First unique FTS lane index for this context, when present.
    pub fts_index: Option<usize>,
    /// First unique vector lane index for this context, when present.
    pub vector_index: Option<usize>,
    /// Best-lane reciprocal-rank score.
    pub score: f64,
}

/// Compact best-per-context result retaining only source index and score.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BestRetrievalIndex {
    /// Selected input index.
    pub candidate_index: usize,
    /// Selected input score.
    pub score: f64,
}

/// Return the bounded per-lane over-fetch count used before hybrid fusion.
#[must_use]
pub const fn hybrid_candidate_limit(limit: usize) -> usize {
    let multiplied = limit.saturating_mul(HYBRID_CANDIDATE_MULTIPLIER);
    let over_fetched = if multiplied > limit {
        multiplied
    } else {
        limit
    };
    if over_fetched < MAX_HYBRID_CANDIDATE_LIMIT {
        over_fetched
    } else {
        MAX_HYBRID_CANDIDATE_LIMIT
    }
}

/// Merge caller-ordered FTS/vector context identities with best-lane reciprocal-rank fusion.
///
/// Duplicate contexts inside one lane are ignored after their original lane position has
/// already consumed a rank. Cross-lane evidence keeps the stronger single-lane contribution
/// without double-counting noisy fallback matches, and equal contributions keep the FTS
/// representative.
///
/// # Errors
///
/// Returns a typed error when a lane is oversized or contains an invalid context identity.
pub fn merge_hybrid_indices<FtsIdentity, VectorIdentity>(
    fts_context_ids: &[FtsIdentity],
    vector_context_ids: &[VectorIdentity],
    limit: usize,
) -> Result<Vec<FusedRetrievalIndex>, RetrievalKernelError>
where
    FtsIdentity: AsRef<str>,
    VectorIdentity: AsRef<str>,
{
    for context_id in fts_context_ids.iter().map(AsRef::as_ref) {
        validate_context_id(context_id)?;
    }
    for context_id in vector_context_ids.iter().map(AsRef::as_ref) {
        validate_context_id(context_id)?;
    }
    validate_lane_count(RetrievalLane::Fts, fts_context_ids.len())?;
    validate_lane_count(RetrievalLane::Vector, vector_context_ids.len())?;
    if limit == 0 {
        return Ok(Vec::new());
    }

    let mut evidence_by_context = HashMap::<&str, FusionIndexEvidence>::new();
    merge_lane_indices(
        &mut evidence_by_context,
        RetrievalLane::Fts,
        fts_context_ids,
    );
    merge_lane_indices(
        &mut evidence_by_context,
        RetrievalLane::Vector,
        vector_context_ids,
    );

    let mut ranked = evidence_by_context.into_values().collect::<Vec<_>>();
    ranked.sort_by(|left, right| {
        right
            .result
            .score
            .total_cmp(&left.result.score)
            .then_with(|| left.first_seen.cmp(&right.first_seen))
    });
    ranked.truncate(limit);
    Ok(ranked.into_iter().map(|evidence| evidence.result).collect())
}

/// Keep the strictly highest-scoring index per context, then rank descending.
///
/// Equal scores retain the first index, and equal context-level scores retain context
/// first-seen order.
///
/// # Errors
///
/// Returns a typed error for invalid identities, non-finite scores, or oversized candidate
/// input.
pub fn rank_best_index_values<Identity>(
    candidates: &[(Identity, f64)],
    limit: usize,
) -> Result<Vec<BestRetrievalIndex>, RetrievalKernelError>
where
    Identity: AsRef<str>,
{
    for (identity, score) in candidates {
        validate_context_id(identity.as_ref())?;
        validate_finite("score", *score)?;
    }
    validate_lane_count(RetrievalLane::Fts, candidates.len())?;
    if limit == 0 {
        return Ok(Vec::new());
    }
    let mut position_by_context = HashMap::<&str, usize>::new();
    // First-seen order; the stable sort below therefore keeps it for equal scores.
    let mut ranked = Vec::<BestRetrievalIndex>::new();
    for (candidate_index, &(ref identity, score)) in candidates.iter().enumerate() {
        let candidate = BestRetrievalIndex {
            candidate_index,
            score,
        };
        let position = *position_by_context
            .entry(identity.as_ref())
            .or_insert(ranked.len());
        if position == ranked.len() {
            ranked.push(candidate);
        } else if score > ranked[position].score {
            ranked[position] = candidate;
        }
    }
    ranked.sort_by(|left, right| right.score.total_cmp(&left.score));
    ranked.truncate(limit);
    Ok(ranked)
}

fn merge_lane_indices<'a, Identity>(
    evidence_by_context: &mut HashMap<&'a str, FusionIndexEvidence>,
    lane: RetrievalLane,
    context_ids: &'a [Identity],
) where
    Identity: AsRef<str>,
{
    let mut seen_context_ids = HashSet::<&str>::new();
    for (lane_index, context_id) in context_ids.iter().map(AsRef::as_ref).enumerate() {
        if !seen_context_ids.insert(context_id) {
            continue;
        }
        let score = reciprocal_rank_contribution(lane, lane_index + 1);
        let representative = CandidateRepresentative { lane, lane_index };
        let first_seen = evidence_by_context.len();
        let evidence =
            evidence_by_context
                .entry(context_id)
                .or_insert_with(|| FusionIndexEvidence {
                    first_seen,
                    result: FusedRetrievalIndex {
                        representative,
                        fts_index: None,
                        vector_index: None,
                        score,
                    },
                });
        if score > evidence.result.score {
            evidence.result.representative = representative;
            evidence.result.score = score;
        }
        match lane {
            RetrievalLane::Fts => evidence.result.fts_index = Some(lane_index),
            RetrievalLane::Vector => evidence.result.vector_index = Some(lane_index),
        }
    }
}

fn reciprocal_rank_contribution(lane: RetrievalLane, rank: usize) -> f64 {
    let rank = u32::try_from(rank).map_or(f64::from(u32::MAX), f64::from);
    let denominator = f64::from(RECIPROCAL_RANK_FUSION_CONSTANT) + rank;
    let contribution = 1.0 / denominator;
    match lane {
        RetrievalLane::Fts => contribution,
        RetrievalLane::Vector => contribution * VECTOR_RECIPROCAL_RANK_WEIGHT,
    }
}

struct FusionIndexEvidence {
    first_seen: usize,
    result: FusedRetrievalIndex,
}
