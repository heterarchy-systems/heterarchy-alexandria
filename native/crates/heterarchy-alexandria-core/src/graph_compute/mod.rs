//! Deterministic graph projection and bounded traversal compute.

mod candidate_selection;
pub(crate) mod projection;
mod read_semantics;
mod traversal;
mod types;

pub use projection::compute_graph;
pub use read_semantics::{
    GraphContextEvidence, GraphContextSignal, GraphProjectionReadResult, GraphReadDirection,
    GraphRelatedNote, read_projection,
};
pub use types::{
    GRAPH_COMPUTE_VERSION, GraphCandidatePathHop, GraphCandidateSelection, GraphComputeError,
    GraphComputeRequest, GraphComputeResult, GraphIndexStatus, GraphProjection,
    GraphProjectionEdge, GraphProjectionIssue, GraphProjectionIssueCode, GraphProjectionIssueKind,
    GraphProjectionMetrics, GraphProjectionNode, GraphSelectedCandidate, GraphSourceEdge,
    GraphSourceNote, GraphTitleRelevance, GraphTraversalRequest, GraphTraversalResult,
    GraphTraversalVisit, MAX_SOURCE_EDGES, MAX_SOURCE_NOTES, TraversalDirection,
};

use types::{MAX_REQUESTS, MAX_SELECTED_GRAPH_CANDIDATES, validate_non_blank};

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
    let traversals = traversal::traverse_projection(projection, traversal_requests)?;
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

#[cfg(test)]
mod tests {
    use super::{
        GraphComputeRequest, GraphIndexStatus, GraphProjection, GraphProjectionEdge,
        GraphProjectionIssueCode, GraphProjectionNode, GraphSourceEdge, GraphSourceNote,
        GraphTraversalRequest, TraversalDirection, compute_graph, traversal::traverse_projection,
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
        let request = match GraphComputeRequest::new(notes, edges) {
            Ok(value) => value,
            Err(error) => unreachable!("valid graph request rejected: {error}"),
        };
        let result = compute_graph(request);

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
        let request = match GraphComputeRequest::new(notes, edges) {
            Ok(value) => value,
            Err(error) => unreachable!("valid graph request rejected: {error}"),
        };
        let result = compute_graph(request);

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
        let request = match GraphComputeRequest::new(notes, edges) {
            Ok(value) => value,
            Err(error) => unreachable!("valid graph request rejected: {error}"),
        };
        let result = compute_graph(request);

        assert!(result.projection.edges.is_empty());
        assert_eq!(result.issues.len(), 1);
        assert_eq!(
            result.issues[0].code(),
            GraphProjectionIssueCode::AmbiguousTargetNote
        );
    }

    #[test]
    fn resolves_exact_project_scoped_legacy_link_without_alias_fallback() {
        let source_id = "00000000-0000-0000-0000-000000000001";
        let other_source_id = "00000000-0000-0000-0000-000000000003";
        let target_id = "00000000-0000-0000-0000-000000000002";
        let legacy_target = format!(
            "{{'id': '{target_id}', 'path': 'Contexts/target.md', 'relation': 'related'}}.md"
        );
        let mut source = note(source_id, "Contexts/source.md", GraphIndexStatus::Indexed);
        source.project = Some("project-a".to_owned());
        let mut other_source = note(
            other_source_id,
            "Contexts/other-source.md",
            GraphIndexStatus::Indexed,
        );
        other_source.project = Some("project-b".to_owned());
        let mut target = note(target_id, "Contexts/target.md", GraphIndexStatus::Indexed);
        target.project = Some("project-a".to_owned());
        target.aliases.extend([
            "target.md', 'relation': 'related'}.md".to_owned(),
            "target.md', 'relation': 'related'}".to_owned(),
        ]);
        let malformed_edge = unresolved_edge(
            "malformed-legacy",
            source_id,
            &format!("{legacy_target}.fake"),
            "related",
        );
        let mut mismatched_id_edge =
            unresolved_edge("mismatched-id", source_id, &legacy_target, "related");
        mismatched_id_edge.target_note_id = Some(other_source_id.to_owned());
        let result = compute_graph(
            match GraphComputeRequest::new(
                vec![source, other_source, target],
                vec![
                    unresolved_edge("legacy", source_id, &legacy_target, "related"),
                    unresolved_edge(
                        "wrong-path",
                        source_id,
                        &legacy_target.replace("target.md", "absent.md"),
                        "related",
                    ),
                    malformed_edge,
                    mismatched_id_edge,
                    unresolved_edge("cross-project", other_source_id, &legacy_target, "related"),
                ],
            ) {
                Ok(value) => value,
                Err(error) => unreachable!("valid graph request rejected: {error}"),
            },
        );

        assert_eq!(result.projection.edges.len(), 1);
        assert_eq!(result.projection.edges[0].target_note_id, target_id);
        assert_eq!(result.issues.len(), 4);
    }
}
