//! `PyO3` conversion adapter for heterarchy-alexandria native compute.
//!
//! This crate must remain a narrow Python/Rust boundary and must not own domain compute.

mod bulk_embedding_runtime_wire;
mod compile_plan_wire;
mod document_batch_wire;
mod document_index_wire;
mod fastembed_runtime;
mod graph_compute_wire;
mod graph_traversal_wire;
mod retrieval_kernel_compact;
#[cfg(test)]
mod tests;

use bulk_embedding_runtime_wire::EMBEDDING_RUNTIME_CONTRACT_VERSION;
use compile_plan_wire::compile_plan_payload;
use document_batch_wire::{
    analyze_document_batch_payload, chunk_markdown_batch_payload, extract_reference_batch_payload,
};
use document_index_wire::compute_document_index_batch_payload;
use fastembed_runtime::{
    MultilingualE5RuntimeBuilder, MultilingualE5Session,
    create_multilingual_e5_runtime_builder as create_runtime_builder,
};
use graph_compute_wire::compute_graph_payload;
use graph_traversal_wire::{
    compute_graph_candidate_selection_payload, compute_graph_projection_read_payload,
};
use heterarchy_alexandria_core::ComputeContractVersion;
use heterarchy_alexandria_core::hash_fingerprint::sha256_text;
use heterarchy_alexandria_core::markdown_chunking::{count_word_tokens, first_chunk};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::pybacked::{PyBackedBytes, PyBackedStr};
use pyo3::types::PyBytes;
use retrieval_kernel_compact::{
    retrieval_hybrid_candidate_limit, retrieval_merge_hybrid_indices,
    retrieval_plan_stitched_chunks, retrieval_rank_best_indices,
};

fn run_json_payload(
    python: Python<'_>,
    payload: PyBackedBytes,
    handler: fn(&[u8]) -> Result<Vec<u8>, String>,
) -> PyResult<Bound<'_, PyBytes>> {
    let encoded = python
        .detach(move || handler(&payload))
        .map_err(PyValueError::new_err)?;
    Ok(PyBytes::new(python, &encoded))
}

/// Version Python requires before it uses this library.
///
/// Raise it with every payload version change, so an older library is refused at
/// load instead of failing its first request.
const NATIVE_LIBRARY_CONTRACT_VERSION: u16 = 5;

#[pyfunction]
fn compute_contract_version() -> u16 {
    NATIVE_LIBRARY_CONTRACT_VERSION
}

#[pyfunction]
fn embedding_runtime_contract_version() -> u16 {
    EMBEDDING_RUNTIME_CONTRACT_VERSION
}

#[pyfunction]
fn analyze_document_batch_json(
    python: Python<'_>,
    payload: PyBackedBytes,
) -> PyResult<Bound<'_, PyBytes>> {
    run_json_payload(python, payload, analyze_document_batch_payload)
}

#[pyfunction]
fn compute_document_index_batch_json(
    python: Python<'_>,
    payload: PyBackedBytes,
) -> PyResult<Bound<'_, PyBytes>> {
    run_json_payload(python, payload, compute_document_index_batch_payload)
}

type FirstChunk = (String, String, usize, String);

#[pyfunction]
fn first_markdown_chunk(
    python: Python<'_>,
    title: PyBackedStr,
    content: PyBackedStr,
    max_chars: usize,
) -> PyResult<Option<FirstChunk>> {
    python.detach(move || {
        let chunk = first_chunk(&title, &content, max_chars)
            .map_err(|error| PyValueError::new_err(error.to_string()))?;
        chunk
            .map(|chunk| {
                let count = count_word_tokens(&chunk.content)
                    .map_err(|error| PyValueError::new_err(error.to_string()))?;
                let digest = sha256_text(&chunk.content);
                Ok((
                    chunk.heading.unwrap_or_default(),
                    chunk.content,
                    count,
                    digest,
                ))
            })
            .transpose()
    })
}

#[pyfunction]
fn chunk_markdown_batch_json(
    python: Python<'_>,
    payload: PyBackedBytes,
) -> PyResult<Bound<'_, PyBytes>> {
    run_json_payload(python, payload, chunk_markdown_batch_payload)
}

#[pyfunction]
fn extract_reference_batch_json(
    python: Python<'_>,
    payload: PyBackedBytes,
) -> PyResult<Bound<'_, PyBytes>> {
    run_json_payload(python, payload, extract_reference_batch_payload)
}

#[pyfunction]
fn compute_graph_json(python: Python<'_>, payload: PyBackedBytes) -> PyResult<Bound<'_, PyBytes>> {
    run_json_payload(python, payload, compute_graph_payload)
}

#[pyfunction]
fn read_graph_projection_json(
    python: Python<'_>,
    payload: PyBackedBytes,
) -> PyResult<Bound<'_, PyBytes>> {
    run_json_payload(python, payload, compute_graph_projection_read_payload)
}

#[pyfunction]
fn select_graph_projection_candidates_json(
    python: Python<'_>,
    payload: PyBackedBytes,
) -> PyResult<Bound<'_, PyBytes>> {
    run_json_payload(python, payload, compute_graph_candidate_selection_payload)
}

#[pyfunction]
fn create_multilingual_e5_runtime_builder(
    python: Python<'_>,
    threads: usize,
) -> PyResult<Py<MultilingualE5RuntimeBuilder>> {
    let builder = create_runtime_builder(threads).map_err(PyValueError::new_err)?;
    Py::new(python, builder)
}

#[pyfunction]
fn sha256_texts(python: Python<'_>, texts: Vec<PyBackedStr>) -> Vec<String> {
    python.detach(move || texts.iter().map(|text| sha256_text(text)).collect())
}

#[pyfunction]
fn compile_plan_json(python: Python<'_>, payload: PyBackedBytes) -> PyResult<Bound<'_, PyBytes>> {
    run_json_payload(python, payload, compile_plan_payload)
}

pub(crate) fn validate_contract_version(actual: u16, error_code: &str) -> Result<(), String> {
    let expected = ComputeContractVersion::CURRENT.value();
    if actual != expected {
        return Err(format!(
            "{error_code}: expected contract version {expected}, found {actual}"
        ));
    }
    Ok(())
}

/// Native module definition for Rust embedding and Python extension builds.
#[cfg_attr(alexandria_extension_module, pymodule(gil_used = true))]
#[cfg_attr(not(alexandria_extension_module), pymodule(submodule, gil_used = true))]
pub mod heterarchy_alexandria_native {
    #[pymodule_export]
    use super::{
        MultilingualE5RuntimeBuilder, MultilingualE5Session, analyze_document_batch_json,
        chunk_markdown_batch_json, compile_plan_json, compute_contract_version,
        compute_document_index_batch_json, compute_graph_json,
        create_multilingual_e5_runtime_builder, embedding_runtime_contract_version,
        extract_reference_batch_json, first_markdown_chunk, read_graph_projection_json,
        retrieval_hybrid_candidate_limit, retrieval_merge_hybrid_indices,
        retrieval_plan_stitched_chunks, retrieval_rank_best_indices,
        select_graph_projection_candidates_json, sha256_texts,
    };
}
