use pyo3::prelude::*;
use serde::Deserialize;

use crate::compile_plan_wire::compile_plan_payload;
use crate::document_batch_wire::{
    analyze_document_batch_payload, chunk_markdown_batch_payload, extract_reference_batch_payload,
};
use crate::graph_compute_wire::compute_graph_payload;

#[test]
fn rust_embedding_keeps_the_module_definition_available() -> PyResult<()> {
    Python::initialize();
    Python::attach(|python| {
        let module =
            pyo3::wrap_pymodule!(crate::heterarchy_alexandria_native)(python).into_bound(python);
        let version: u16 = module
            .getattr("compute_contract_version")?
            .call0()?
            .extract()?;
        assert_eq!(version, 2);
        let embedding_runtime_version: u16 = module
            .getattr("embedding_runtime_contract_version")?
            .call0()?
            .extract()?;
        assert_eq!(embedding_runtime_version, 4);
        let _builder_type = module.getattr("MultilingualE5RuntimeBuilder")?;
        let _session_type = module.getattr("MultilingualE5Session")?;
        let builder = module
            .getattr("create_multilingual_e5_runtime_builder")?
            .call1((4,))?;
        builder.call_method0("close")?;
        builder.call_method0("close")?;
        assert!(module.getattr("embed_multilingual_e5_query").is_err());
        assert!(module.getattr("run_bulk_embedding_batch_json").is_err());
        assert!(module.getattr("prepare_bulk_embedding_batch_json").is_err());
        assert!(
            module
                .getattr("finalize_bulk_embedding_batch_json")
                .is_err()
        );
        assert!(module.getattr("compute_retrieval_kernel_json").is_err());
        assert!(
            module
                .getattr("compute_context_reindex_manifest_json")
                .is_err()
        );
        assert!(module.getattr("resolve_note_targets_json").is_err());
        Ok(())
    })
}

#[derive(Deserialize)]
struct DigestCorpus {
    cases: Vec<DigestCase>,
}

#[derive(Deserialize)]
struct DigestCase {
    case_id: String,
    text: String,
    content_hash: String,
}

/// The vault index stores these digests, so the exported function must never drift.
#[test]
fn sha256_texts_matches_the_frozen_corpus() -> PyResult<()> {
    let corpus: DigestCorpus =
        match serde_json::from_str(include_str!("../../../corpora/fingerprint/v1/cases.json")) {
            Ok(value) => value,
            Err(error) => unreachable!("fingerprint corpus must be valid JSON: {error}"),
        };
    let texts = corpus
        .cases
        .iter()
        .map(|case| case.text.as_str())
        .collect::<Vec<_>>();
    Python::initialize();
    let digests: Vec<String> = Python::attach(|python| {
        pyo3::wrap_pymodule!(crate::heterarchy_alexandria_native)(python)
            .into_bound(python)
            .getattr("sha256_texts")?
            .call1((texts,))?
            .extract()
    })?;
    assert_eq!(digests.len(), corpus.cases.len());
    for (case, digest) in corpus.cases.iter().zip(&digests) {
        assert_eq!(digest, &case.content_hash, "{}", case.case_id);
    }
    Ok(())
}

#[test]
fn adapter_rejects_unknown_contract_and_domain_versions() {
    type PayloadHandler = fn(&[u8]) -> Result<Vec<u8>, String>;
    let cases: &[(&[u8], PayloadHandler, &str)] = &[
        (
            br#"{"contract_version": 2, "documents": []}"#,
            analyze_document_batch_payload,
            "expected contract version 1, found 2",
        ),
        (
            br#"{"contract_version": 1, "chunking_version": 2, "max_chars": 1400, "overlap_chars": 160, "documents": []}"#,
            chunk_markdown_batch_payload,
            "expected chunking version 1, found 2",
        ),
        (
            br#"{"contract_version": 1, "extraction_version": 2, "documents": []}"#,
            extract_reference_batch_payload,
            "expected extraction version 1, found 2",
        ),
        (
            br#"{"contract_version": 1, "graph_compute_version": 1, "source_notes": [], "source_edges": []}"#,
            compute_graph_payload,
            "expected graph compute version 2, found 1",
        ),
        (
            br#"{"contract_version": 2, "policy": {"chunk_max_chars": 600, "chunk_overlap_chars": 80, "embedding_fingerprint_key": "embed-v1"}, "current": {"documents": []}, "previous": {"embedding_fingerprint_key": "embed-v1", "documents": []}}"#,
            compile_plan_payload,
            "expected contract version 3, found 2",
        ),
    ];
    for (payload, handler, expected_message) in cases {
        match handler(payload) {
            Ok(_) => unreachable!("unsupported version must fail: {expected_message}"),
            Err(error) => assert!(
                error.contains(expected_message),
                "expected `{expected_message}` in `{error}`"
            ),
        }
    }
}
