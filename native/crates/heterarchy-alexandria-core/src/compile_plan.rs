//! Deterministic knowledge compile planning over already-analyzed documents.
//!
//! Diffs current analyzed source snapshots against previous compiled state,
//! composing the manifest and graph resolution authorities.

mod planning;
mod types;

use std::collections::BTreeMap;

use planning::{DocumentIndexes, build_upserts, validate_manifest};
use sha2::{Digest, Sha256};
pub use types::{
    COMPILE_PLAN_VERSION, CompileChunkAction, CompileChunkPlan, CompileDiagnostic,
    CompileDocumentAction, CompileDocumentInput, CompileDocumentRemoval, CompileDocumentUpsert,
    CompileEdgeAction, CompileEdgeInput, CompileEdgePlan, CompileEdgeResolution, CompilePlan,
    CompilePlanError, CompilePolicy, CurrentSourceSnapshot, EmbeddingAction,
    EmbeddingDocumentDelta, EmbeddingReason, PreviousCompilationSnapshot, PreviousDocumentState,
};

use crate::context_reindex_manifest::{ContextReindexManifestIssue, ManifestCandidateKind};
use crate::document_analysis::validate_identity;
use crate::graph_compute::projection::{LinkIndex, LinkTarget};
use crate::hash_fingerprint::sha256_text;
use crate::markdown_chunking::ChunkPolicy;

/// Compile a deterministic diff plan from current and previous snapshots.
///
/// Unchanged source hashes skip document/chunk/edge work and re-embed only on
/// embedding-policy change; metadata-only edits update without re-embedding.
///
/// # Errors
///
/// Returns an error on an invalid policy or inconsistent inputs.
pub fn compile_plan(
    current: &CurrentSourceSnapshot,
    previous: &PreviousCompilationSnapshot,
    policy: &CompilePolicy,
) -> Result<CompilePlan, CompilePlanError> {
    validate_compile_policy(policy)?;
    let document_indexes = build_document_indexes(current, previous)?;
    let links = build_link_index(&current.documents)?;
    let manifest = validate_manifest(&document_indexes);
    let (upserts, mut resolution_diagnostics) =
        build_upserts(&document_indexes, previous, policy, &manifest, &links);
    let removals = build_removals(&document_indexes);
    let mut diagnostics = manifest_diagnostics(manifest.issues);
    diagnostics.append(&mut resolution_diagnostics);

    let policy_version = sha256_text(&serde_json::to_string(policy).map_err(|error| {
        CompilePlanError::new(format!("COMPILE_PLAN_SERIALIZE_FAILED: {error}"))
    })?);
    let plan = CompilePlan {
        contract_version: COMPILE_PLAN_VERSION,
        compiler_version: COMPILE_PLAN_VERSION,
        policy_version,
        upserts,
        removals,
        diagnostics,
        plan_fingerprint: String::new(),
    };
    let plan_fingerprint = fingerprint_plan(&plan)?;
    Ok(CompilePlan {
        plan_fingerprint,
        ..plan
    })
}

fn validate_compile_policy(policy: &CompilePolicy) -> Result<(), CompilePlanError> {
    ChunkPolicy::new(policy.chunk_max_chars, policy.chunk_overlap_chars)
        .map_err(|error| CompilePlanError::new(format!("COMPILE_POLICY_INVALID: {error}")))?;
    if policy.embedding_fingerprint_key.trim().is_empty() {
        return Err(CompilePlanError::new(
            "COMPILE_POLICY_INVALID: embedding_fingerprint_key must not be blank",
        ));
    }
    Ok(())
}

fn build_document_indexes<'current, 'previous>(
    current: &'current CurrentSourceSnapshot,
    previous: &'previous PreviousCompilationSnapshot,
) -> Result<DocumentIndexes<'current, 'previous>, CompilePlanError> {
    let mut current_by_path = BTreeMap::new();
    for document in &current.documents {
        if current_by_path
            .insert(document.relative_path.as_str(), document)
            .is_some()
        {
            return Err(CompilePlanError::new(format!(
                "COMPILE_INPUT_INVALID: duplicate current document path {}",
                document.relative_path
            )));
        }
    }
    let mut previous_by_path = BTreeMap::new();
    for state in &previous.documents {
        if state.chunk_hashes.is_none()
            && let Some(doc) = current_by_path.get(state.relative_path.as_str())
            && (doc.source_hash != state.source_hash
                || doc.note_id != state.note_id
                || !doc.chunk_hashes.is_empty()
                || !doc.edges.is_empty()
                || !state.edge_ids.is_empty())
        {
            return Err(CompilePlanError::new(format!(
                "COMPILE_INPUT_INVALID: missing previous details for {}",
                state.relative_path
            )));
        }
        if previous_by_path
            .insert(state.relative_path.as_str(), state)
            .is_some()
        {
            return Err(CompilePlanError::new(format!(
                "COMPILE_INPUT_INVALID: duplicate previous document path {}",
                state.relative_path
            )));
        }
    }
    Ok(DocumentIndexes {
        current_by_path,
        previous_by_path,
    })
}

fn build_link_index(documents: &[CompileDocumentInput]) -> Result<LinkIndex<'_>, CompilePlanError> {
    for document in documents {
        validate_identity("document_id", &document.note_id)
            .and_then(|()| validate_identity("relative_path", &document.relative_path))
            .map_err(|error| CompilePlanError::new(format!("COMPILE_INPUT_INVALID: {error}")))?;
    }
    Ok(LinkIndex::new(documents.iter().map(|document| {
        LinkTarget {
            note_id: &document.note_id,
            relative_path: &document.relative_path,
            title: &document.title,
            aliases: &document.aliases,
            project: document.manifest_candidate.as_ref().and_then(|candidate| {
                if candidate.note_id.as_str() != document.note_id
                    || candidate.relative_path.as_str() != document.relative_path
                {
                    return None;
                }
                match &candidate.kind {
                    ManifestCandidateKind::Context { identity, .. } => identity.project.as_deref(),
                    ManifestCandidateKind::NonContext => None,
                }
            }),
        }
    })))
}

fn build_removals(document_indexes: &DocumentIndexes<'_, '_>) -> Vec<CompileDocumentRemoval> {
    document_indexes
        .previous_by_path
        .iter()
        .filter(|(relative_path, _)| {
            !document_indexes
                .current_by_path
                .contains_key(*relative_path)
        })
        .map(|(relative_path, state)| CompileDocumentRemoval {
            note_id: state.note_id.clone(),
            relative_path: (*relative_path).to_owned(),
        })
        .collect()
}

fn manifest_diagnostics(issues: Vec<ContextReindexManifestIssue>) -> Vec<CompileDiagnostic> {
    issues
        .into_iter()
        .map(|issue| CompileDiagnostic {
            relative_path: issue.relative_path,
            context_id: issue.context_id,
            message: issue.message,
        })
        .collect()
}

fn fingerprint_plan(plan: &CompilePlan) -> Result<String, CompilePlanError> {
    let mut digest = Sha256::new();
    digest.update(&plan.policy_version);
    digest.update("\u{1f}");
    for upsert in &plan.upserts {
        digest.update(&upsert.relative_path);
        digest.update("\u{1e}");
        digest.update(&upsert.note_id);
        digest.update("\u{1e}");
        digest.update(&upsert.source_hash);
        digest.update("\u{1e}");
        for chunk in &upsert.chunks {
            digest.update(&chunk.content_hash);
            digest.update("\u{1d}");
        }
        digest.update("\u{1e}");
        for edge in &upsert.edges {
            digest.update(&edge.edge_id);
            digest.update("\u{1d}");
        }
        digest.update("\u{1e}");
        for edge_id in &upsert.removed_edge_ids {
            digest.update(edge_id);
            digest.update("\u{1d}");
        }
        digest.update("\u{1e}");
        let embedding_json = serde_json::to_string(&upsert.embedding).map_err(|error| {
            CompilePlanError::new(format!("COMPILE_PLAN_SERIALIZE_FAILED: {error}"))
        })?;
        digest.update(&embedding_json);
        digest.update("\u{1f}");
    }
    for removal in &plan.removals {
        digest.update(&removal.relative_path);
        digest.update("\u{1f}");
    }
    for diagnostic in &plan.diagnostics {
        digest.update(&diagnostic.message);
        digest.update("\u{1f}");
    }
    Ok(format!("{:x}", digest.finalize()))
}
