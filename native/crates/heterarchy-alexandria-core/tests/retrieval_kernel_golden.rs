//! Frozen-corpus parity for deterministic retrieval candidate compute.

use heterarchy_alexandria_core::retrieval_kernel::{
    RetrievalLane, hybrid_candidate_limit, merge_hybrid_indices, rank_best_index_values,
};
use serde::Deserialize;

const GOLDEN_CORPUS: &str = include_str!("../../../corpora/retrieval_kernel/v1/cases.json");

#[derive(Debug, Deserialize)]
struct GoldenCorpus {
    schema_version: u16,
    feature: String,
    candidate_limit_cases: Vec<CandidateLimitCase>,
    fusion_cases: Vec<FusionCase>,
    best_match_cases: Vec<BestMatchCase>,
}

#[derive(Debug, Deserialize)]
struct CandidateLimitCase {
    limit: usize,
    expected: usize,
}

#[derive(Debug, Deserialize)]
struct FusionCase {
    case_id: String,
    limit: usize,
    fts_matches: Vec<CandidateWire>,
    vector_matches: Vec<CandidateWire>,
    expected: Vec<ExpectedFusion>,
}

#[derive(Debug, Deserialize)]
struct BestMatchCase {
    case_id: String,
    limit: usize,
    matches: Vec<CandidateWire>,
    expected: Vec<ExpectedBest>,
}

#[derive(Debug, Deserialize)]
struct CandidateWire {
    context_id: String,
    score: f64,
}

#[derive(Debug, Deserialize)]
struct ExpectedFusion {
    context_id: String,
    representative: ExpectedRepresentative,
    score: f64,
}

#[derive(Debug, PartialEq, Deserialize)]
struct ExpectedRepresentative {
    lane: String,
    lane_index: usize,
}

#[derive(Debug, PartialEq, Deserialize)]
struct ExpectedBest {
    candidate_index: usize,
    score: f64,
}

#[test]
fn retrieval_kernel_matches_the_frozen_corpus() {
    let corpus: GoldenCorpus = match serde_json::from_str(GOLDEN_CORPUS) {
        Ok(value) => value,
        Err(error) => unreachable!("retrieval kernel corpus must be valid JSON: {error}"),
    };
    assert_eq!(corpus.schema_version, 1);
    assert_eq!(corpus.feature, "retrieval_kernel");

    for case in corpus.candidate_limit_cases {
        assert_eq!(hybrid_candidate_limit(case.limit), case.expected);
    }
    for case in corpus.fusion_cases {
        let fts = context_ids(&case.fts_matches);
        let vector = context_ids(&case.vector_matches);
        let actual = match merge_hybrid_indices(&fts, &vector, case.limit) {
            Ok(value) => value,
            Err(error) => unreachable!("{} fusion failed: {error}", case.case_id),
        };
        assert_eq!(actual.len(), case.expected.len(), "{}", case.case_id);
        for (item, expected) in actual.iter().zip(&case.expected) {
            let index = item.representative.lane_index;
            let (lane, context_id) = match item.representative.lane {
                RetrievalLane::Fts => ("fts", fts[index]),
                RetrievalLane::Vector => ("vector", vector[index]),
            };
            assert_eq!(context_id, expected.context_id, "{}", case.case_id);
            assert_eq!(lane, expected.representative.lane, "{}", case.case_id);
            assert_eq!(
                index, expected.representative.lane_index,
                "{}",
                case.case_id
            );
            assert_eq!(
                item.score.to_bits(),
                expected.score.to_bits(),
                "{}",
                case.case_id
            );
        }
    }
    for case in corpus.best_match_cases {
        let candidates = case
            .matches
            .iter()
            .map(|item| (item.context_id.as_str(), item.score))
            .collect::<Vec<_>>();
        let actual = match rank_best_index_values(&candidates, case.limit) {
            Ok(value) => value,
            Err(error) => unreachable!("{} best-match ranking failed: {error}", case.case_id),
        };
        let actual = actual
            .into_iter()
            .map(|item| ExpectedBest {
                candidate_index: item.candidate_index,
                score: item.score,
            })
            .collect::<Vec<_>>();
        assert_eq!(actual, case.expected, "{} best-match parity", case.case_id);
    }
}

fn context_ids(candidates: &[CandidateWire]) -> Vec<&str> {
    candidates
        .iter()
        .map(|candidate| candidate.context_id.as_str())
        .collect()
}
