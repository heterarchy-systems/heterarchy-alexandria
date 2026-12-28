//! Typed inputs for an owned E5 session. Python hands over fields, never formatted passages.

use heterarchy_alexandria_core::bulk_embedding::{
    BulkEmbeddingPolicy, BulkEmbeddingPreparation, BulkEmbeddingRequest, EmbeddingDocumentInput,
    EmbeddingInputKind, EmbeddingModelContract, prepare_embedding_batch,
};
use heterarchy_alexandria_core::document_analysis::DocumentId;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::pybacked::PyBackedStr;
use pyo3::types::PySequence;

pub(crate) const EMBEDDING_RUNTIME_CONTRACT_VERSION: u16 = 5;

#[derive(FromPyObject)]
pub(crate) struct EmbeddingModelWire {
    provider: String,
    model: String,
    provider_version: String,
    pooling_mode: String,
    normalize: bool,
    dimensions: usize,
    document_input_format: String,
}

#[derive(FromPyObject)]
pub(crate) struct EmbeddingDocumentWire {
    item_id: PyBackedStr,
    content: PyBackedStr,
    title: Option<PyBackedStr>,
    heading: Option<PyBackedStr>,
}

// PyBackedStr pins immutable Python strings until the detached conversion finishes.
pub(crate) fn extract_documents(
    inputs: &Bound<'_, PySequence>,
) -> PyResult<Vec<EmbeddingDocumentWire>> {
    let count = inputs.len()?;
    BulkEmbeddingRequest::validate_size(count, 0)
        .map_err(|error| PyValueError::new_err(invalid_input(error)))?;
    let mut documents = Vec::with_capacity(count);
    let mut bytes = 0usize;
    for index in 0..count {
        let row: EmbeddingDocumentWire = inputs.get_item(index)?.extract()?;
        bytes = bytes
            .saturating_add(row.content.len())
            .saturating_add(row.title.as_deref().map_or(0, str::len))
            .saturating_add(row.heading.as_deref().map_or(0, str::len));
        BulkEmbeddingRequest::validate_size(count, bytes)
            .map_err(|error| PyValueError::new_err(invalid_input(error)))?;
        documents.push(row);
    }
    Ok(documents)
}

pub(crate) fn prepare_documents(
    model: EmbeddingModelWire,
    documents: Vec<EmbeddingDocumentWire>,
    batch_size: usize,
) -> Result<BulkEmbeddingPreparation, String> {
    let policy = BulkEmbeddingPolicy::new(batch_size).map_err(invalid_input)?;
    let model = EmbeddingModelContract {
        provider: model.provider,
        model: model.model,
        provider_version: model.provider_version,
        pooling_mode: model.pooling_mode,
        normalize: model.normalize,
        dimensions: model.dimensions,
        document_input_format: model.document_input_format,
        input_kind: EmbeddingInputKind::E5Passage,
    };
    let documents = documents
        .into_iter()
        .map(|row| {
            let id = DocumentId::new(row.item_id.to_string()).map_err(invalid_input)?;
            EmbeddingDocumentInput::new(
                id,
                row.content.to_string(),
                row.title.as_deref().map(str::to_owned),
                row.heading.as_deref().map(str::to_owned),
            )
            .map_err(invalid_input)
        })
        .collect::<Result<_, _>>()?;
    let request = BulkEmbeddingRequest::new(model, policy, documents).map_err(invalid_input)?;
    prepare_embedding_batch(request).map_err(invalid_input)
}

fn invalid_input(error: impl std::fmt::Display) -> String {
    format!("NATIVE_BULK_EMBEDDING_INPUT_ERROR: {error}")
}
