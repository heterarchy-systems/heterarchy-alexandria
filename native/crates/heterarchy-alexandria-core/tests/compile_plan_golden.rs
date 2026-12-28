//! Golden tests for the deterministic compile-plan authority.

use std::error::Error;

use heterarchy_alexandria_core::compile_plan::{
    CompileChunkAction, CompileDocumentAction, CompileDocumentInput, CompileEdgeAction,
    CompileEdgeInput, CompileEdgeResolution, CompilePolicy, CurrentSourceSnapshot, EmbeddingAction,
    EmbeddingReason, PreviousCompilationSnapshot, PreviousDocumentState, compile_plan,
};
use heterarchy_alexandria_core::context_reindex_manifest::{
    ContextReindexIdentity, ContextReindexManifestCandidate, ManifestCandidateKind,
};

const POLICY_KEY: &str = "embed-v1";

fn policy() -> CompilePolicy {
    CompilePolicy {
        chunk_max_chars: 600,
        chunk_overlap_chars: 80,
        embedding_fingerprint_key: String::from(POLICY_KEY),
    }
}

/// One document whose source hash and chunk hashes follow from `chunks`.
fn document(relative_path: &str, note_id: &str, chunks: &[&str]) -> CompileDocumentInput {
    CompileDocumentInput {
        relative_path: String::from(relative_path),
        note_id: String::from(note_id),
        title: String::from("Sample Note"),
        aliases: Vec::new(),
        source_hash: format!("source:{}", chunks.join("|")),
        chunk_hashes: chunks.iter().map(|hash| String::from(*hash)).collect(),
        edges: vec![edge("edge-1", "Contexts/other.md")],
        manifest_candidate: None,
    }
}

fn edge(edge_id: &str, target_path: &str) -> CompileEdgeInput {
    CompileEdgeInput {
        edge_id: String::from(edge_id),
        target_note_id: None,
        target_path: String::from(target_path),
    }
}

fn compiled(document: &CompileDocumentInput) -> PreviousDocumentState {
    PreviousDocumentState {
        note_id: document.note_id.clone(),
        relative_path: document.relative_path.clone(),
        source_hash: document.source_hash.clone(),
        chunk_hashes: Some(document.chunk_hashes.clone()),
        edge_ids: document
            .edges
            .iter()
            .map(|edge| edge.edge_id.clone())
            .collect(),
    }
}

fn previous(documents: Vec<PreviousDocumentState>) -> PreviousCompilationSnapshot {
    PreviousCompilationSnapshot {
        embedding_fingerprint_key: String::from(POLICY_KEY),
        documents,
    }
}

#[test]
fn full_compile_treats_empty_previous_as_added_work() -> Result<(), Box<dyn Error>> {
    let current = CurrentSourceSnapshot {
        documents: vec![document("Contexts/a.md", "note-a", &["c1", "c2"])],
    };
    let plan = compile_plan(&current, &previous(Vec::new()), &policy())?;
    assert_eq!(plan.upserts.len(), 1);
    let upsert = &plan.upserts[0];
    assert_eq!(upsert.action, CompileDocumentAction::Added);
    assert_eq!(upsert.embedding.action, EmbeddingAction::Reembed);
    assert_eq!(upsert.embedding.reason, EmbeddingReason::DocumentAdded);
    assert_eq!(upsert.chunks.len(), 2);
    assert!(
        upsert
            .chunks
            .iter()
            .all(|chunk| chunk.action == CompileChunkAction::Add)
    );
    assert_eq!(upsert.edges[0].action, CompileEdgeAction::Add);
    Ok(())
}

#[test]
fn unchanged_document_produces_no_work_until_policy_changes() -> Result<(), Box<dyn Error>> {
    let unchanged = document("Contexts/a.md", "note-a", &["c1"]);
    let previous = previous(vec![compiled(&unchanged)]);
    let current = CurrentSourceSnapshot {
        documents: vec![unchanged],
    };
    let incremental = compile_plan(&current, &previous, &policy())?;
    assert!(incremental.upserts.is_empty());
    assert!(incremental.removals.is_empty());

    let new_policy = CompilePolicy {
        embedding_fingerprint_key: String::from("embed-v2"),
        ..policy()
    };
    let mut compact = previous.clone();
    compact.documents[0].chunk_hashes = None;
    compact.documents[0].edge_ids.clear();
    let mut unchanged = current.clone();
    unchanged.documents[0].chunk_hashes.clear();
    unchanged.documents[0].edges.clear();
    let skipped = compile_plan(&unchanged, &compact, &policy())?;
    assert_eq!(incremental.plan_fingerprint, skipped.plan_fingerprint);
    let refresh = compile_plan(&unchanged, &compact, &new_policy)?;
    assert_eq!(
        refresh.upserts[0].action,
        CompileDocumentAction::EmbeddingOnly
    );
    assert_eq!(
        refresh.upserts[0].embedding.reason,
        EmbeddingReason::EmbeddingPolicyChanged
    );
    assert!(refresh.upserts[0].embedding.chunk_indexes.is_empty());
    assert!(refresh.diagnostics.is_empty());
    unchanged.documents[0].source_hash.push('x');
    assert!(compile_plan(&unchanged, &compact, &policy()).is_err());

    let reembed = compile_plan(&current, &previous, &new_policy)?;
    assert_eq!(reembed.upserts.len(), 1);
    let upsert = &reembed.upserts[0];
    assert_eq!(upsert.action, CompileDocumentAction::EmbeddingOnly);
    assert_eq!(
        upsert.embedding.reason,
        EmbeddingReason::EmbeddingPolicyChanged
    );
    assert_eq!(upsert.chunks[0].action, CompileChunkAction::Keep);
    Ok(())
}

#[test]
fn metadata_only_change_avoids_reembedding() -> Result<(), Box<dyn Error>> {
    let mut changed = document("Contexts/a.md", "note-a", &["c1"]);
    let previous = previous(vec![compiled(&changed)]);
    changed.source_hash = String::from("source:new frontmatter");
    let plan = compile_plan(
        &CurrentSourceSnapshot {
            documents: vec![changed],
        },
        &previous,
        &policy(),
    )?;
    assert_eq!(plan.upserts[0].action, CompileDocumentAction::Updated);
    assert_eq!(plan.upserts[0].embedding.action, EmbeddingAction::None);
    assert_eq!(plan.upserts[0].chunks[0].action, CompileChunkAction::Keep);
    Ok(())
}

#[test]
fn changed_content_reembeds_only_changed_chunks_and_diffs_edges() -> Result<(), Box<dyn Error>> {
    let mut before = document("Contexts/a.md", "note-a", &["same", "old"]);
    before.edges.push(edge("vanished-edge", "Contexts/gone.md"));
    let mut after = document("Contexts/a.md", "note-a", &["same", "new", "appended"]);
    after.edges.push(edge("edge-2", "Contexts/b.md"));
    let target = document("Contexts/b.md", "note-b", &["target"]);
    let previous = previous(vec![compiled(&before), compiled(&target)]);
    let plan = compile_plan(
        &CurrentSourceSnapshot {
            documents: vec![after, target],
        },
        &previous,
        &policy(),
    )?;
    assert_eq!(plan.upserts.len(), 1);
    let upsert = &plan.upserts[0];
    assert_eq!(upsert.action, CompileDocumentAction::Updated);
    assert_eq!(upsert.embedding.reason, EmbeddingReason::ChunksChanged);
    assert_eq!(upsert.embedding.chunk_indexes, [1, 2]);
    let chunk_actions: Vec<_> = upsert.chunks.iter().map(|chunk| chunk.action).collect();
    assert_eq!(
        chunk_actions,
        [
            CompileChunkAction::Keep,
            CompileChunkAction::Update,
            CompileChunkAction::Add
        ]
    );
    assert_eq!(upsert.removed_edge_ids, ["vanished-edge"]);
    assert_eq!(upsert.edges[0].action, CompileEdgeAction::Keep);
    assert_eq!(upsert.edges[0].resolution, CompileEdgeResolution::Missing);
    assert_eq!(upsert.edges[1].action, CompileEdgeAction::Add);
    assert_eq!(upsert.edges[1].resolution, CompileEdgeResolution::Resolved);
    assert_eq!(upsert.edges[1].target_note_id.as_deref(), Some("note-b"));
    assert_eq!(plan.diagnostics.len(), 1);
    assert!(
        plan.diagnostics[0]
            .message
            .starts_with("Missing: edge target")
    );
    Ok(())
}

#[test]
fn removed_documents_become_removals() -> Result<(), Box<dyn Error>> {
    let gone = document("Contexts/gone.md", "note-gone", &["c1"]);
    let plan = compile_plan(
        &CurrentSourceSnapshot {
            documents: Vec::new(),
        },
        &previous(vec![compiled(&gone)]),
        &policy(),
    )?;
    assert!(plan.upserts.is_empty());
    assert_eq!(plan.removals.len(), 1);
    assert_eq!(plan.removals[0].note_id, "note-gone");
    Ok(())
}

#[test]
fn manifest_duplicate_is_reported_and_not_accepted() -> Result<(), Box<dyn Error>> {
    let context = |relative_path: &str| {
        let mut input = document(relative_path, "note-dup", &["c1"]);
        input.edges.clear();
        input.manifest_candidate = Some(ContextReindexManifestCandidate {
            note_id: String::from("note-dup"),
            relative_path: String::from(relative_path),
            canonical_relative_path: String::from(relative_path),
            kind: ManifestCandidateKind::Context {
                identity: Box::new(ContextReindexIdentity {
                    scope: Some(String::from("project:Project")),
                    visibility: Some(String::from("PROJECT")),
                    publication: Default::default(),
                    project: Some(String::from("Project")),
                    workspace_id: None,
                    agent_id: None,
                    user_id: None,
                    session_id: None,
                    content_hash: Some(String::from("hash-dup")),
                }),
                supersedes_context_id: None,
                superseded_by_context_id: None,
            },
        });
        input
    };
    let plan = compile_plan(
        &CurrentSourceSnapshot {
            documents: vec![context("Contexts/b.md"), context("Contexts/a.md")],
        },
        &previous(Vec::new()),
        &policy(),
    )?;
    assert!(plan.upserts[0].manifest_accepted);
    assert!(!plan.upserts[1].manifest_accepted);
    assert_eq!(plan.diagnostics.len(), 1);
    assert_eq!(plan.diagnostics[0].relative_path, "Contexts/b.md");
    Ok(())
}

#[test]
fn input_order_does_not_change_the_plan() -> Result<(), Box<dyn Error>> {
    let mut documents = vec![
        document("Contexts/a.md", "note-a", &["a"]),
        document("Contexts/b.md", "note-b", &["b"]),
        document("Contexts/c.md", "note-c", &["c"]),
    ];
    let compile = |documents: Vec<CompileDocumentInput>| {
        compile_plan(
            &CurrentSourceSnapshot { documents },
            &previous(Vec::new()),
            &policy(),
        )
    };
    let ordered = compile(documents.clone())?;
    documents.reverse();
    let shuffled = compile(documents)?;
    assert_eq!(
        serde_json::to_string(&ordered)?,
        serde_json::to_string(&shuffled)?
    );
    Ok(())
}
