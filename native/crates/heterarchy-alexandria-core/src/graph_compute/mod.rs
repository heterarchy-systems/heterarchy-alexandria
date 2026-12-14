//! Deterministic graph projection, diff, and bounded algorithm compute.

mod algorithms;
mod candidate_selection;
pub(crate) mod projection;
mod read_semantics;
mod types;

use crate::ComputeContractVersion;

pub use read_semantics::{
    GraphContextEvidence, GraphContextSignal, GraphProjectionReadResult, GraphReadDirection,
    GraphRelatedNote, read_projection,
};
pub use types::{
    AmbiguousLinkName, GRAPH_COMPUTE_VERSION, GraphAdjacency, GraphAnalysis, GraphCandidatePathHop,
    GraphCandidateSelection, GraphComputeError, GraphComputeRequest, GraphComputeResult,
    GraphCycleComponent, GraphIndexStatus, GraphLineageRequest, GraphLineageResult,
    GraphProjection, GraphProjectionBatch, GraphProjectionDiff, GraphProjectionEdge,
    GraphProjectionIssue, GraphProjectionIssueCode, GraphProjectionMetrics, GraphProjectionNode,
    GraphSelectedCandidate, GraphSourceEdge, GraphSourceNote, GraphStructuralDiagnostics,
    GraphTitleRelevance, GraphTraversalRequest, GraphTraversalResult, GraphTraversalVisit,
    TraversalDirection,
};

use types::{MAX_REQUESTS, MAX_SELECTED_GRAPH_CANDIDATES, validate_non_blank};

/// Execute bounded deterministic traversal over an already-built active projection.
///
/// This path intentionally skips projection construction, cycle analysis, orphan analysis, and
/// diff calculation so retrieval can reuse the Python-owned active graph snapshot without
/// rebuilding it for every search.
///
/// # Errors
///
/// Returns an error for excessive request counts, invalid traversal bounds, duplicate projected
/// node identities, or projected edges whose endpoints are missing.
pub fn traverse_projection(
    projection: &GraphProjection,
    traversal_requests: &[GraphTraversalRequest],
) -> Result<Vec<GraphTraversalResult>, GraphComputeError> {
    if traversal_requests.len() > MAX_REQUESTS {
        return Err(GraphComputeError::new(format!(
            "graph traversal request count exceeds the {MAX_REQUESTS} item limit"
        )));
    }
    for request in traversal_requests {
        request.validate()?;
    }
    algorithms::traverse_projection(projection, traversal_requests)
}

/// Traverse one active projection and select a small relevance-bounded graph candidate set.
///
/// Selection first ranks normalized query/title character-trigram overlap, then uses graph
/// distance, multi-seed support, and stable traversal order as deterministic tie-breakers.
/// Python remains authority for hydrating selected note identities and applying retrieval policy.
///
/// # Errors
///
/// Returns an error for blank queries, excessive request or candidate counts, invalid traversal
/// bounds, duplicate projected node identities, or projected edges whose endpoints are missing.
pub fn select_projection_candidates(
    projection: &GraphProjection,
    traversal_requests: &[GraphTraversalRequest],
    primary_note_ids: &[String],
    query: &str,
    max_candidates: usize,
    min_shared_trigrams: usize,
) -> Result<GraphCandidateSelection, GraphComputeError> {
    validate_non_blank("graph candidate query", query)?;
    if traversal_requests.len() > MAX_REQUESTS {
        return Err(GraphComputeError::new(format!(
            "graph traversal request count exceeds the {MAX_REQUESTS} item limit"
        )));
    }
    if primary_note_ids.len() > MAX_SELECTED_GRAPH_CANDIDATES {
        return Err(GraphComputeError::new(format!(
            "primary note count exceeds the {MAX_SELECTED_GRAPH_CANDIDATES} item limit"
        )));
    }
    if max_candidates == 0 || max_candidates > MAX_SELECTED_GRAPH_CANDIDATES {
        return Err(GraphComputeError::new(format!(
            "max_candidates must be between 1 and {MAX_SELECTED_GRAPH_CANDIDATES}"
        )));
    }
    if min_shared_trigrams == 0 {
        return Err(GraphComputeError::new(
            "min_shared_trigrams must be one or greater",
        ));
    }
    for request in traversal_requests {
        request.validate()?;
    }
    let traversals = algorithms::traverse_projection(projection, traversal_requests)?;
    candidate_selection::select_candidates(
        projection,
        traversals,
        traversal_requests,
        primary_note_ids,
        query,
        max_candidates,
        min_shared_trigrams,
    )
}

/// Build the healthy projection and execute bounded deterministic graph algorithms.
///
/// # Errors
///
/// Returns an error when source projection inputs violate graph invariants or when bounded graph
/// analysis cannot be completed for the validated request.
pub fn compute_graph(
    request: GraphComputeRequest,
) -> Result<GraphComputeResult, GraphComputeError> {
    let GraphComputeRequest {
        source_notes,
        source_edges,
        previous_projection,
        batch_size,
        traversal_requests,
        lineage_requests,
        include_batches,
        include_analysis,
    } = request;
    let projection_result = projection::build_projection(
        source_notes,
        source_edges,
        batch_size,
        include_batches,
        include_analysis,
    );
    let analysis = if include_analysis {
        algorithms::analyze_projection(
            &projection_result.projection,
            previous_projection.as_ref(),
            &traversal_requests,
            &lineage_requests,
        )?
    } else {
        GraphAnalysis::default()
    };
    Ok(GraphComputeResult {
        contract_version: ComputeContractVersion::CURRENT.value(),
        graph_compute_version: GRAPH_COMPUTE_VERSION,
        projection: projection_result.projection,
        batches: projection_result.batches,
        issues: projection_result.issues,
        metrics: projection_result.metrics,
        structural_diagnostics: projection_result.structural_diagnostics,
        analysis,
    })
}

#[cfg(test)]
mod tests {
    use super::{
        GraphComputeRequest, GraphIndexStatus, GraphLineageRequest, GraphProjection,
        GraphProjectionEdge, GraphProjectionIssueCode, GraphProjectionNode, GraphSourceEdge,
        GraphSourceNote, GraphTraversalRequest, TraversalDirection, compute_graph,
        traverse_projection,
    };
    use crate::document_analysis::{DocumentId, RelativeVaultPath};
    use unicode_normalization::UnicodeNormalization;

    fn note(note_id: &str, path: &str, status: GraphIndexStatus) -> GraphSourceNote {
        let note_id = match DocumentId::new(note_id.to_owned()) {
            Ok(value) => value,
            Err(error) => unreachable!("valid note id rejected: {error}"),
        };
        let relative_path = match RelativeVaultPath::new(path.to_owned()) {
            Ok(value) => value,
            Err(error) => unreachable!("valid path rejected: {error}"),
        };
        GraphSourceNote {
            note_id,
            relative_path,
            alexandria_type: "context".to_owned(),
            title: path.to_owned(),
            status: "active".to_owned(),
            project: None,
            aliases: Vec::new(),
            index_status: status,
        }
    }

    fn edge(edge_id: &str, source: &str, target: &str, relation: &str) -> GraphSourceEdge {
        GraphSourceEdge {
            edge_id: edge_id.to_owned(),
            source_note_id: source.to_owned(),
            source_path: format!("Contexts/{source}.md"),
            target_note_id: Some(target.to_owned()),
            target_path: format!("Contexts/{target}.md"),
            relation: relation.to_owned(),
            confidence: 1.0,
            source_kind: "frontmatter".to_owned(),
        }
    }

    fn projection_node(note_id: &str) -> GraphProjectionNode {
        GraphProjectionNode {
            note_id: note_id.to_owned(),
            relative_path: format!("Contexts/{note_id}.md"),
            alexandria_type: "context".to_owned(),
            title: note_id.to_uppercase(),
            status: "active".to_owned(),
            project: None,
        }
    }

    fn projection_edge(
        edge_id: &str,
        source: &str,
        target: &str,
        relation: &str,
        source_kind: &str,
    ) -> GraphProjectionEdge {
        GraphProjectionEdge {
            edge_id: edge_id.to_owned(),
            source_note_id: source.to_owned(),
            source_path: format!("Contexts/{source}.md"),
            target_note_id: target.to_owned(),
            target_path: format!("Contexts/{target}.md"),
            relation: relation.to_owned(),
            confidence: 1.0,
            source_kind: source_kind.to_owned(),
        }
    }

    fn unresolved_edge(
        edge_id: &str,
        source: &str,
        target_path: &str,
        relation: &str,
    ) -> GraphSourceEdge {
        GraphSourceEdge {
            edge_id: edge_id.to_owned(),
            source_note_id: source.to_owned(),
            source_path: format!("Contexts/{source}.md"),
            target_note_id: None,
            target_path: target_path.to_owned(),
            relation: relation.to_owned(),
            confidence: 1.0,
            source_kind: "wikilink".to_owned(),
        }
    }

    #[test]
    fn computes_projection_cycles_orphans_traversal_lineage_and_diff() {
        let notes = vec![
            note("a", "Contexts/a.md", GraphIndexStatus::Indexed),
            note("b", "Contexts/b.md", GraphIndexStatus::Indexed),
            note("c", "Contexts/c.md", GraphIndexStatus::Indexed),
            note("orphan", "Contexts/orphan.md", GraphIndexStatus::Indexed),
        ];
        let edges = vec![
            edge("e1", "a", "b", "supersedes"),
            edge("e2", "b", "c", "supersedes"),
            edge("e3", "c", "a", "related"),
        ];
        let request = match GraphComputeRequest::new(
            notes,
            edges,
            Some(GraphProjection::default()),
            2,
            vec![GraphTraversalRequest {
                request_id: "impact-a".to_owned(),
                start_note_id: "a".to_owned(),
                direction: TraversalDirection::Outgoing,
                relations: Vec::new(),
                max_depth: 3,
                max_results: 10,
            }],
            vec![GraphLineageRequest {
                request_id: "lineage-b".to_owned(),
                note_id: "b".to_owned(),
                max_depth: 4,
                max_results: 10,
            }],
        ) {
            Ok(value) => value,
            Err(error) => unreachable!("valid graph request rejected: {error}"),
        };
        let result = match compute_graph(request) {
            Ok(value) => value,
            Err(error) => unreachable!("graph compute failed: {error}"),
        };
        assert_eq!(result.projection.nodes.len(), 4);
        assert_eq!(result.batches.len(), 2);
        assert_eq!(result.analysis.orphan_note_ids, vec!["orphan"]);
        assert_eq!(result.analysis.cycles.len(), 1);
        assert_eq!(result.analysis.cycles[0].note_ids, vec!["a", "b", "c"]);
        assert_eq!(result.analysis.traversals[0].visits.len(), 3);
        assert_eq!(
            result.analysis.lineages[0]
                .supersedes
                .iter()
                .map(|visit| visit.note_id.as_str())
                .collect::<Vec<_>>(),
            vec!["c"]
        );
        assert_eq!(
            result.analysis.lineages[0]
                .superseded_by
                .iter()
                .map(|visit| visit.note_id.as_str())
                .collect::<Vec<_>>(),
            vec!["a"]
        );
        assert_eq!(result.analysis.diff.added_node_ids.len(), 4);
        assert_eq!(result.analysis.diff.added_edge_ids.len(), 3);
    }

    #[test]
    fn traverses_active_projection_without_rebuilding_and_respects_depth_relation_and_cycles() {
        let projection = GraphProjection {
            nodes: vec![
                projection_node("a"),
                projection_node("b"),
                projection_node("c"),
            ],
            edges: vec![
                projection_edge("e1", "a", "b", "wikilink", "wikilink"),
                projection_edge("e2", "b", "c", "wikilink", "wikilink"),
                projection_edge("e3", "c", "a", "related", "frontmatter"),
            ],
        };
        let requests = vec![
            GraphTraversalRequest {
                request_id: "depth-one".to_owned(),
                start_note_id: "a".to_owned(),
                direction: TraversalDirection::Outgoing,
                relations: vec!["wikilink".to_owned()],
                max_depth: 1,
                max_results: 10,
            },
            GraphTraversalRequest {
                request_id: "depth-two".to_owned(),
                start_note_id: "a".to_owned(),
                direction: TraversalDirection::Outgoing,
                relations: vec!["wikilink".to_owned()],
                max_depth: 2,
                max_results: 10,
            },
            GraphTraversalRequest {
                request_id: "cycle-safe".to_owned(),
                start_note_id: "a".to_owned(),
                direction: TraversalDirection::Outgoing,
                relations: Vec::new(),
                max_depth: 8,
                max_results: 10,
            },
        ];

        let results = match traverse_projection(&projection, &requests) {
            Ok(value) => value,
            Err(error) => unreachable!("valid active projection traversal failed: {error}"),
        };

        assert_eq!(
            results[0]
                .visits
                .iter()
                .map(|visit| (visit.note_id.as_str(), visit.depth))
                .collect::<Vec<_>>(),
            vec![("a", 0), ("b", 1)]
        );
        assert!(results[0].truncated);
        assert_eq!(
            results[1]
                .visits
                .iter()
                .map(|visit| (visit.note_id.as_str(), visit.depth))
                .collect::<Vec<_>>(),
            vec![("a", 0), ("b", 1), ("c", 2)]
        );
        assert!(!results[1].truncated);
        assert_eq!(results[2].visits.len(), 3);
        assert!(!results[2].truncated);
    }

    #[test]
    fn resolves_nfc_and_nfd_equivalent_paths_without_changing_case_semantics() {
        let nfd_path = "Contexts/기능/Café.md".nfd().collect::<String>();
        let notes = vec![
            note("source", "Contexts/source.md", GraphIndexStatus::Indexed),
            note("target", &nfd_path, GraphIndexStatus::Indexed),
        ];
        let edges = vec![unresolved_edge(
            "unicode-edge",
            "source",
            "Contexts/기능/Café.md",
            "related",
        )];
        let request = match GraphComputeRequest::new(notes, edges, None, 10, Vec::new(), Vec::new())
        {
            Ok(value) => value,
            Err(error) => unreachable!("valid graph request rejected: {error}"),
        };
        let result = match compute_graph(request) {
            Ok(value) => value,
            Err(error) => unreachable!("graph compute failed: {error}"),
        };

        assert!(result.issues.is_empty());
        assert_eq!(result.projection.edges.len(), 1);
        assert_eq!(result.projection.edges[0].target_note_id, "target");
    }

    #[test]
    fn resolves_windows_separator_and_unicode_equivalent_exact_paths() {
        let windows_nfd_path = "Contexts\\기능\\Café.md".nfd().collect::<String>();
        let notes = vec![
            note("source", "Contexts/source.md", GraphIndexStatus::Indexed),
            note("target", &windows_nfd_path, GraphIndexStatus::Indexed),
            note(
                "same-stem",
                "Contexts/other/Café.md",
                GraphIndexStatus::Indexed,
            ),
        ];
        let edges = vec![unresolved_edge(
            "windows-unicode-edge",
            "source",
            "Contexts/기능/Café.md",
            "related",
        )];
        let request = match GraphComputeRequest::new(notes, edges, None, 10, Vec::new(), Vec::new())
        {
            Ok(value) => value,
            Err(error) => unreachable!("valid graph request rejected: {error}"),
        };
        let result = match compute_graph(request) {
            Ok(value) => value,
            Err(error) => unreachable!("graph compute failed: {error}"),
        };

        assert!(result.issues.is_empty());
        assert_eq!(result.projection.edges.len(), 1);
        assert_eq!(result.projection.edges[0].target_note_id, "target");
    }

    #[test]
    fn rejects_nfc_colliding_paths_as_ambiguous() {
        let nfd_path = "Contexts/기능/Café.md".nfd().collect::<String>();
        let notes = vec![
            note("source", "Contexts/source.md", GraphIndexStatus::Indexed),
            note(
                "target-nfc",
                "Contexts/기능/Café.md",
                GraphIndexStatus::Indexed,
            ),
            note("target-nfd", &nfd_path, GraphIndexStatus::Indexed),
        ];
        let edges = vec![unresolved_edge(
            "collision-edge",
            "source",
            "Contexts/기능/Café.md",
            "related",
        )];
        let request = match GraphComputeRequest::new(notes, edges, None, 10, Vec::new(), Vec::new())
        {
            Ok(value) => value,
            Err(error) => unreachable!("valid graph request rejected: {error}"),
        };
        let result = match compute_graph(request) {
            Ok(value) => value,
            Err(error) => unreachable!("graph compute failed: {error}"),
        };

        assert!(result.projection.edges.is_empty());
        assert_eq!(result.issues.len(), 1);
        assert_eq!(
            result.issues[0].code,
            GraphProjectionIssueCode::AmbiguousTargetNote
        );
    }

    #[test]
    fn fast_projection_only_mode_skips_batches_and_analysis_preserving_projection() {
        let notes = vec![
            note("a", "Contexts/a.md", GraphIndexStatus::Indexed),
            note("b", "Contexts/b.md", GraphIndexStatus::Indexed),
            note("err", "Contexts/err.md", GraphIndexStatus::Error),
        ];
        let edges = vec![
            edge("e1", "a", "b", "related"),
            unresolved_edge("e2", "a", "Contexts/missing.md", "related"),
        ];
        let full_request = match GraphComputeRequest::new(
            notes.clone(),
            edges.clone(),
            None,
            1,
            Vec::new(),
            Vec::new(),
        ) {
            Ok(value) => value,
            Err(error) => unreachable!("valid full request rejected: {error}"),
        };
        let fast_request =
            match GraphComputeRequest::new(notes, edges, None, 1, Vec::new(), Vec::new()) {
                Ok(value) => value.with_output_options(false, false),
                Err(error) => unreachable!("valid fast request rejected: {error}"),
            };
        let full = match compute_graph(full_request) {
            Ok(value) => value,
            Err(error) => unreachable!("full graph compute failed: {error}"),
        };
        let fast = match compute_graph(fast_request) {
            Ok(value) => value,
            Err(error) => unreachable!("fast graph compute failed: {error}"),
        };

        assert_eq!(fast.projection, full.projection);
        assert_eq!(fast.issues, full.issues);
        assert_eq!(fast.metrics, full.metrics);
        assert!(!full.batches.is_empty());
        assert!(fast.batches.is_empty());
        assert!(!full.analysis.adjacency.is_empty());
        assert!(fast.analysis.adjacency.is_empty());
        assert!(fast.analysis.cycles.is_empty());
        assert!(fast.analysis.orphan_note_ids.is_empty());
    }
}
