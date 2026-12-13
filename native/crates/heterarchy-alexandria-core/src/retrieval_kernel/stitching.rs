use std::cmp::Reverse;

use super::types::RetrievalKernelError;

/// Ranked candidate byte-size and heading metadata for deterministic sibling stitching.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct StitchCandidateInput {
    /// UTF-8 byte length of the seed chunk.
    pub seed_bytes: usize,
    /// UTF-8 byte length of the preceding sibling chunk, when available.
    pub prev_bytes: Option<usize>,
    /// UTF-8 byte length of the following sibling chunk, when available.
    pub next_bytes: Option<usize>,
    /// Whether the preceding sibling shares the seed chunk heading path.
    pub prev_same_heading: bool,
    /// Whether the following sibling shares the seed chunk heading path.
    pub next_same_heading: bool,
}

/// Inclusion plan for one ranked candidate's seed and immediate sibling chunks.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct StitchCandidatePlan {
    /// Whether to include the preceding sibling chunk.
    pub include_prev: bool,
    /// Whether to include the seed chunk.
    pub include_seed: bool,
    /// Whether to include the following sibling chunk.
    pub include_next: bool,
}

#[derive(Clone, Copy)]
struct SiblingOption {
    is_next: bool,
    same_heading: bool,
    bytes: usize,
}

/// Plan deterministic two-pass sibling chunk stitching under byte and record budgets.
///
/// Pass 1 reserves a diversity floor of seed chunks across ranked candidates up to
/// `record_budget` and `byte_budget` (always retaining the first candidate's seed when
/// `byte_budget > 0` so the caller can truncate it). Pass 2 spends any residual byte
/// budget on immediate siblings (`-1`/`+1`), bounded by `max_chunks_per_context` and
/// `max_context_byte_share_pct`, prioritizing same-heading siblings and breaking ties in
/// favor of forward (`+1`) continuation.
///
/// # Errors
///
/// Returns a typed [`RetrievalKernelError`] when `max_chunks_per_context < 1` or
/// `max_context_byte_share_pct` is outside `1..=100`.
pub fn plan_stitched_chunks(
    candidates: &[StitchCandidateInput],
    byte_budget: usize,
    record_budget: usize,
    max_chunks_per_context: usize,
    max_context_byte_share_pct: usize,
) -> Result<Vec<StitchCandidatePlan>, RetrievalKernelError> {
    if max_chunks_per_context < 1 {
        return Err(RetrievalKernelError::invalid_input(
            "max_chunks_per_context must be at least 1",
        ));
    }
    if !(1..=100).contains(&max_context_byte_share_pct) {
        return Err(RetrievalKernelError::invalid_input(
            "max_context_byte_share_pct must be between 1 and 100",
        ));
    }

    let mut plans = vec![
        StitchCandidatePlan {
            include_prev: false,
            include_seed: false,
            include_next: false,
        };
        candidates.len()
    ];
    if candidates.is_empty() || byte_budget == 0 || record_budget == 0 {
        return Ok(plans);
    }

    let mut remaining_budget = byte_budget;
    let mut selected_indices = Vec::with_capacity(candidates.len().min(record_budget));
    for (idx, candidate) in candidates.iter().enumerate() {
        if selected_indices.len() >= record_budget {
            break;
        }
        if candidate.seed_bytes <= remaining_budget {
            plans[idx].include_seed = true;
            remaining_budget -= candidate.seed_bytes;
            selected_indices.push(idx);
        } else if selected_indices.is_empty() && remaining_budget > 0 {
            plans[idx].include_seed = true;
            remaining_budget = 0;
            selected_indices.push(idx);
        }
    }

    if remaining_budget > 0 && max_chunks_per_context > 1 {
        let share_cap = byte_budget.saturating_mul(max_context_byte_share_pct) / 100;
        for &idx in &selected_indices {
            expand_candidate_siblings(
                &candidates[idx],
                &mut plans[idx],
                share_cap,
                max_chunks_per_context,
                &mut remaining_budget,
            );
        }
    }

    Ok(plans)
}

fn expand_candidate_siblings(
    candidate: &StitchCandidateInput,
    plan: &mut StitchCandidatePlan,
    share_cap: usize,
    max_chunks_per_context: usize,
    remaining_budget: &mut usize,
) {
    let per_context_cap = candidate.seed_bytes.max(share_cap);
    let mut used_context_bytes = candidate.seed_bytes;
    let mut chunk_count = 1_usize;

    let mut siblings = [SiblingOption {
        is_next: false,
        same_heading: false,
        bytes: 0,
    }; 2];
    let mut sibling_count = 0_usize;
    if let Some(prev_bytes) = candidate.prev_bytes {
        siblings[sibling_count] = SiblingOption {
            is_next: false,
            same_heading: candidate.prev_same_heading,
            bytes: prev_bytes,
        };
        sibling_count += 1;
    }
    if let Some(next_bytes) = candidate.next_bytes {
        siblings[sibling_count] = SiblingOption {
            is_next: true,
            same_heading: candidate.next_same_heading,
            bytes: next_bytes,
        };
        sibling_count += 1;
    }

    let available = &mut siblings[..sibling_count];
    available.sort_by_key(|option| Reverse((option.same_heading, option.is_next)));

    for option in available.iter() {
        if chunk_count < max_chunks_per_context
            && used_context_bytes.saturating_add(option.bytes) <= per_context_cap
            && option.bytes <= *remaining_budget
        {
            if option.is_next {
                plan.include_next = true;
            } else {
                plan.include_prev = true;
            }
            used_context_bytes = used_context_bytes.saturating_add(option.bytes);
            *remaining_budget -= option.bytes;
            chunk_count += 1;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{StitchCandidateInput, StitchCandidatePlan, plan_stitched_chunks};
    use crate::retrieval_kernel::RetrievalKernelErrorCode;

    fn plan(prev: bool, seed: bool, next: bool) -> StitchCandidatePlan {
        StitchCandidatePlan {
            include_prev: prev,
            include_seed: seed,
            include_next: next,
        }
    }

    fn run_plan(
        candidates: &[StitchCandidateInput],
        byte_budget: usize,
        record_budget: usize,
        max_chunks_per_context: usize,
        max_context_byte_share_pct: usize,
    ) -> Vec<StitchCandidatePlan> {
        match plan_stitched_chunks(
            candidates,
            byte_budget,
            record_budget,
            max_chunks_per_context,
            max_context_byte_share_pct,
        ) {
            Ok(plans) => plans,
            Err(error) => unreachable!("valid stitching plan failed: {error}"),
        }
    }

    #[test]
    fn diversity_floor_prevents_rank_one_siblings_from_starving_later_ranks() {
        // Five seeds take 5 * 200 = 1000 bytes, leaving 200 bytes residual for Pass 2.
        // Rank #1 can take only one 200-byte sibling after all five seeds are secured.
        let candidates = vec![
            StitchCandidateInput {
                seed_bytes: 200,
                prev_bytes: Some(200),
                next_bytes: Some(200),
                prev_same_heading: true,
                next_same_heading: true,
            };
            5
        ];

        let plans = run_plan(&candidates, 1_200, 5, 3, 40);

        assert_eq!(
            plans,
            vec![
                plan(false, true, true),
                plan(false, true, false),
                plan(false, true, false),
                plan(false, true, false),
                plan(false, true, false),
            ]
        );
    }

    #[test]
    fn share_cap_and_chunk_cap_bound_per_context_expansion() {
        // Budget 1000, 40% share cap => 400 bytes per context.
        // Candidate 0: seed 200 + next 150 = 350 <= 400; adding prev 150 would reach 500 > 400.
        // Candidate 1: seed 100 + next 100 + prev 100 = 300 <= 400 (all 3 chunks fit).
        let candidates = [
            StitchCandidateInput {
                seed_bytes: 200,
                prev_bytes: Some(150),
                next_bytes: Some(150),
                prev_same_heading: true,
                next_same_heading: true,
            },
            StitchCandidateInput {
                seed_bytes: 100,
                prev_bytes: Some(100),
                next_bytes: Some(100),
                prev_same_heading: true,
                next_same_heading: true,
            },
        ];

        let plans_three_chunks = run_plan(&candidates, 1_000, 5, 3, 40);
        assert_eq!(
            plans_three_chunks,
            vec![plan(false, true, true), plan(true, true, true)]
        );

        let plans_two_chunks = run_plan(&candidates, 1_000, 5, 2, 40);
        assert_eq!(
            plans_two_chunks,
            vec![plan(false, true, true), plan(false, true, true)]
        );

        let plans_seed_only = run_plan(&candidates, 1_000, 5, 1, 40);
        assert_eq!(
            plans_seed_only,
            vec![plan(false, true, false), plan(false, true, false)]
        );
    }

    #[test]
    fn same_heading_takes_priority_and_next_wins_equal_heading_ties() {
        // Residual budget fits exactly one 100-byte sibling per test case.
        let prev_same_heading = [StitchCandidateInput {
            seed_bytes: 200,
            prev_bytes: Some(100),
            next_bytes: Some(100),
            prev_same_heading: true,
            next_same_heading: false,
        }];
        assert_eq!(
            run_plan(&prev_same_heading, 300, 5, 3, 100),
            vec![plan(true, true, false)]
        );

        let both_different_heading = [StitchCandidateInput {
            seed_bytes: 200,
            prev_bytes: Some(100),
            next_bytes: Some(100),
            prev_same_heading: false,
            next_same_heading: false,
        }];
        assert_eq!(
            run_plan(&both_different_heading, 300, 5, 3, 100),
            vec![plan(false, true, true)]
        );

        // If higher-priority next sibling exceeds residual budget, smaller prev sibling still fits.
        let fallback_to_smaller_sibling = [StitchCandidateInput {
            seed_bytes: 200,
            prev_bytes: Some(80),
            next_bytes: Some(150),
            prev_same_heading: true,
            next_same_heading: true,
        }];
        assert_eq!(
            run_plan(&fallback_to_smaller_sibling, 300, 5, 3, 100),
            vec![plan(true, true, false)]
        );
    }

    #[test]
    fn oversized_first_seed_retains_seed_without_siblings_or_later_records() {
        let candidates = [
            StitchCandidateInput {
                seed_bytes: 500,
                prev_bytes: Some(50),
                next_bytes: Some(50),
                prev_same_heading: true,
                next_same_heading: true,
            },
            StitchCandidateInput {
                seed_bytes: 50,
                prev_bytes: Some(20),
                next_bytes: Some(20),
                prev_same_heading: true,
                next_same_heading: true,
            },
        ];

        let plans = run_plan(&candidates, 200, 5, 3, 40);
        assert_eq!(
            plans,
            vec![plan(false, true, false), plan(false, false, false)]
        );
    }

    #[test]
    fn record_budget_and_zero_budgets_behave_deterministically() {
        let candidates = [
            StitchCandidateInput {
                seed_bytes: 100,
                prev_bytes: Some(50),
                next_bytes: Some(50),
                prev_same_heading: true,
                next_same_heading: true,
            },
            StitchCandidateInput {
                seed_bytes: 100,
                prev_bytes: Some(50),
                next_bytes: Some(50),
                prev_same_heading: true,
                next_same_heading: true,
            },
        ];

        assert_eq!(
            run_plan(&candidates, 1_000, 1, 3, 40),
            vec![plan(true, true, true), plan(false, false, false)]
        );
        assert_eq!(
            run_plan(&candidates, 0, 5, 3, 40),
            vec![plan(false, false, false), plan(false, false, false)]
        );
        assert_eq!(
            run_plan(&candidates, 1_000, 0, 3, 40),
            vec![plan(false, false, false), plan(false, false, false)]
        );
        assert_eq!(run_plan(&[], 1_000, 5, 3, 40), Vec::new());
    }

    #[test]
    fn invalid_stitching_parameters_return_typed_errors() {
        for (max_chunks, share_pct) in [(0, 40), (3, 0), (3, 101)] {
            match plan_stitched_chunks(&[], 1_000, 5, max_chunks, share_pct) {
                Ok(_) => unreachable!(
                    "invalid parameters ({max_chunks}, {share_pct}) must return an error"
                ),
                Err(error) => assert_eq!(error.code, RetrievalKernelErrorCode::InvalidInput),
            }
        }
    }
}
