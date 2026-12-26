use std::collections::{BTreeMap, HashSet};

use super::types::{
    CompileChunkAction, CompileChunkPlan, CompileDiagnostic, CompileDocumentAction,
    CompileDocumentInput, CompileDocumentUpsert, CompileEdgeAction, CompileEdgePlan,
    CompileEdgeResolution, CompilePolicy, CurrentSourceSnapshot, EmbeddingAction,
    EmbeddingDocumentDelta, EmbeddingReason, PreviousCompilationSnapshot, PreviousDocumentState,
};
use crate::context_reindex_manifest::{
    ContextReindexManifestCandidate, ContextReindexManifestIssue, validate_context_reindex_manifest,
};
use crate::graph_compute::projection::{LinkIndex, TargetResolution};

pub(super) struct ManifestValidation<'current> {
    /// Accepted `(note_id, relative_path)` pairs.
    accepted: HashSet<(&'current str, &'current str)>,
    pub(super) issues: Vec<ContextReindexManifestIssue>,
}

pub(super) struct DocumentIndexes<'current, 'previous> {
    pub(super) current_by_path: BTreeMap<&'current str, &'current CompileDocumentInput>,
    pub(super) previous_by_path: BTreeMap<&'previous str, &'previous PreviousDocumentState>,
}

pub(super) fn validate_manifest(current: &CurrentSourceSnapshot) -> ManifestValidation<'_> {
    let candidates: Vec<&ContextReindexManifestCandidate> = current
        .documents
        .iter()
        .filter_map(|document| document.manifest_candidate.as_ref())
        .collect();
    let result = validate_context_reindex_manifest(&candidates);
    let accepted = result
        .accepted_indices
        .iter()
        .map(|index| {
            let candidate = candidates[*index];
            (candidate.note_id.as_str(), candidate.relative_path.as_str())
        })
        .collect();
    ManifestValidation {
        accepted,
        issues: result.issues,
    }
}

pub(super) fn build_upserts(
    document_indexes: &DocumentIndexes<'_, '_>,
    previous: &PreviousCompilationSnapshot,
    policy: &CompilePolicy,
    manifest: &ManifestValidation<'_>,
    links: &LinkIndex<'_>,
) -> (Vec<CompileDocumentUpsert>, Vec<CompileDiagnostic>) {
    let mut upserts = Vec::new();
    let mut diagnostics = Vec::new();
    for (relative_path, document) in &document_indexes.current_by_path {
        let previous_state = document_indexes
            .previous_by_path
            .get(relative_path)
            .copied();
        let Some((action, initial_embedding)) =
            document_action(previous_state, &document.source_hash, previous, policy)
        else {
            continue;
        };
        let (chunks, changed_chunk_indexes) = build_chunk_plans(document, previous_state);
        upserts.push(CompileDocumentUpsert {
            relative_path: document.relative_path.clone(),
            note_id: document.note_id.clone(),
            source_hash: document.source_hash.clone(),
            action,
            manifest_accepted: document_manifest_accepted(document, manifest),
            chunks,
            edges: build_edge_plans(document, previous_state, links, &mut diagnostics),
            removed_edge_ids: removed_edge_ids(document, previous_state),
            embedding: embedding_for_action(action, initial_embedding, changed_chunk_indexes),
        });
    }
    (upserts, diagnostics)
}

fn document_action(
    previous_state: Option<&PreviousDocumentState>,
    source_hash: &str,
    previous: &PreviousCompilationSnapshot,
    policy: &CompilePolicy,
) -> Option<(CompileDocumentAction, EmbeddingDocumentDelta)> {
    match previous_state {
        None => Some((
            CompileDocumentAction::Added,
            EmbeddingDocumentDelta {
                action: EmbeddingAction::Reembed,
                reason: EmbeddingReason::DocumentAdded,
                chunk_indexes: Vec::new(),
            },
        )),
        Some(state) if state.source_hash == source_hash => {
            if state.chunk_hashes.is_empty() {
                Some((
                    CompileDocumentAction::EmbeddingOnly,
                    EmbeddingDocumentDelta {
                        action: EmbeddingAction::Reembed,
                        reason: EmbeddingReason::ChunksChanged,
                        chunk_indexes: Vec::new(),
                    },
                ))
            } else if previous.embedding_fingerprint_key == policy.embedding_fingerprint_key {
                None
            } else {
                Some((
                    CompileDocumentAction::EmbeddingOnly,
                    EmbeddingDocumentDelta {
                        action: EmbeddingAction::Reembed,
                        reason: EmbeddingReason::EmbeddingPolicyChanged,
                        chunk_indexes: Vec::new(),
                    },
                ))
            }
        }
        Some(_) => Some((
            CompileDocumentAction::Updated,
            EmbeddingDocumentDelta {
                action: EmbeddingAction::None,
                reason: EmbeddingReason::None,
                chunk_indexes: Vec::new(),
            },
        )),
    }
}

fn document_manifest_accepted(
    document: &CompileDocumentInput,
    manifest: &ManifestValidation<'_>,
) -> bool {
    document
        .manifest_candidate
        .as_ref()
        .is_none_or(|candidate| {
            manifest
                .accepted
                .contains(&(candidate.note_id.as_str(), candidate.relative_path.as_str()))
        })
}

fn build_chunk_plans(
    document: &CompileDocumentInput,
    previous_state: Option<&PreviousDocumentState>,
) -> (Vec<CompileChunkPlan>, Vec<usize>) {
    let source_unchanged =
        previous_state.is_some_and(|state| state.source_hash == document.source_hash);
    let mut chunks = Vec::with_capacity(document.chunk_hashes.len());
    let mut changed_chunk_indexes = Vec::new();
    for (index, content_hash) in document.chunk_hashes.iter().enumerate() {
        let previous_hash = previous_state.and_then(|state| state.chunk_hashes.get(index));
        let action = if source_unchanged || previous_hash == Some(content_hash) {
            CompileChunkAction::Keep
        } else {
            changed_chunk_indexes.push(index);
            if previous_hash.is_some() {
                CompileChunkAction::Update
            } else {
                CompileChunkAction::Add
            }
        };
        chunks.push(CompileChunkPlan {
            content_hash: content_hash.clone(),
            action,
        });
    }
    (chunks, changed_chunk_indexes)
}

fn build_edge_plans(
    document: &CompileDocumentInput,
    previous_state: Option<&PreviousDocumentState>,
    links: &LinkIndex<'_>,
    diagnostics: &mut Vec<CompileDiagnostic>,
) -> Vec<CompileEdgePlan> {
    let previous_edge_ids: HashSet<&str> = previous_state
        .into_iter()
        .flat_map(|state| state.edge_ids.iter().map(String::as_str))
        .collect();
    let mut edges = Vec::with_capacity(document.edges.len());
    for edge in &document.edges {
        let (resolution, target_note_id) = match links.resolve(
            &document.note_id,
            edge.target_note_id.as_deref(),
            &edge.target_path,
        ) {
            TargetResolution::Resolved(note) => (
                CompileEdgeResolution::Resolved,
                Some(note.note_id.to_owned()),
            ),
            TargetResolution::Ambiguous => (CompileEdgeResolution::Ambiguous, None),
            TargetResolution::Missing => (CompileEdgeResolution::Missing, None),
        };
        if resolution != CompileEdgeResolution::Resolved {
            diagnostics.push(CompileDiagnostic {
                relative_path: document.relative_path.clone(),
                context_id: document.note_id.clone(),
                message: format!(
                    "{resolution:?}: edge target {} was not uniquely resolved by the graph authority",
                    edge.target_path
                ),
            });
        }
        edges.push(CompileEdgePlan {
            edge_id: edge.edge_id.clone(),
            action: if previous_edge_ids.contains(edge.edge_id.as_str()) {
                CompileEdgeAction::Keep
            } else {
                CompileEdgeAction::Add
            },
            resolution,
            target_note_id,
        });
    }
    edges
}

fn removed_edge_ids(
    document: &CompileDocumentInput,
    previous_state: Option<&PreviousDocumentState>,
) -> Vec<String> {
    let current_edge_ids: HashSet<&str> = document
        .edges
        .iter()
        .map(|edge| edge.edge_id.as_str())
        .collect();
    let mut removed: Vec<String> = previous_state
        .into_iter()
        .flat_map(|state| &state.edge_ids)
        .filter(|edge_id| !current_edge_ids.contains(edge_id.as_str()))
        .cloned()
        .collect();
    removed.sort();
    removed
}

fn embedding_for_action(
    action: CompileDocumentAction,
    initial: EmbeddingDocumentDelta,
    changed_chunk_indexes: Vec<usize>,
) -> EmbeddingDocumentDelta {
    match action {
        CompileDocumentAction::Added | CompileDocumentAction::EmbeddingOnly => initial,
        CompileDocumentAction::Updated if changed_chunk_indexes.is_empty() => {
            EmbeddingDocumentDelta {
                action: EmbeddingAction::None,
                reason: EmbeddingReason::None,
                chunk_indexes: Vec::new(),
            }
        }
        CompileDocumentAction::Updated => EmbeddingDocumentDelta {
            action: EmbeddingAction::Reembed,
            reason: EmbeddingReason::ChunksChanged,
            chunk_indexes: changed_chunk_indexes,
        },
    }
}
