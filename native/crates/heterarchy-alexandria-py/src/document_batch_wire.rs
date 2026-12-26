use heterarchy_alexandria_core::document_analysis::{
    DocumentBatch, DocumentId, DocumentInput, RelativeVaultPath, analyze_batch,
};
use heterarchy_alexandria_core::markdown_chunking::{
    ChunkBatch, ChunkDocumentInput, ChunkPolicy, MARKDOWN_CHUNKING_VERSION, chunk_batch,
};
use heterarchy_alexandria_core::reference_extraction::{
    FrontmatterEdgeInput, REFERENCE_EXTRACTION_VERSION, ReferenceBatch, ReferenceDocumentInput,
    extract_reference_batch,
};
use serde::Deserialize;

use crate::validate_contract_version;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct DocumentBatchWire {
    contract_version: u16,
    documents: Vec<DocumentWire>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct DocumentWire {
    document_id: String,
    relative_path: String,
    text: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct ChunkBatchWire {
    contract_version: u16,
    chunking_version: u16,
    max_chars: usize,
    overlap_chars: usize,
    documents: Vec<ChunkDocumentWire>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct ChunkDocumentWire {
    document_id: String,
    relative_path: String,
    title: String,
    content: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct ReferenceBatchWire {
    contract_version: u16,
    extraction_version: u16,
    documents: Vec<ReferenceDocumentWire>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct ReferenceDocumentWire {
    note_id: String,
    relative_path: String,
    alexandria_root: String,
    body: String,
    frontmatter_edges: Vec<FrontmatterEdgeWire>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct FrontmatterEdgeWire {
    target_path: Option<String>,
    target_note_id: Option<String>,
    relation: String,
    source_field: String,
}

pub(crate) fn analyze_document_batch_payload(payload: &[u8]) -> Result<Vec<u8>, String> {
    let wire: DocumentBatchWire = serde_json::from_slice(payload)
        .map_err(|error| format!("NATIVE_DOCUMENT_ANALYSIS_INPUT_ERROR: {error}"))?;
    validate_contract_version(
        wire.contract_version,
        "NATIVE_DOCUMENT_ANALYSIS_CONTRACT_ERROR",
    )?;

    let documents = wire
        .documents
        .into_iter()
        .map(document_from_wire)
        .collect::<Result<Vec<_>, _>>()?;
    let batch = DocumentBatch::new(documents)
        .map_err(|error| format!("NATIVE_DOCUMENT_ANALYSIS_INPUT_ERROR: {error}"))?;
    let result = analyze_batch(batch);
    serde_json::to_vec(&result)
        .map_err(|error| format!("NATIVE_DOCUMENT_ANALYSIS_OUTPUT_ERROR: {error}"))
}

pub(crate) fn chunk_markdown_batch_payload(payload: &[u8]) -> Result<Vec<u8>, String> {
    let wire: ChunkBatchWire = serde_json::from_slice(payload)
        .map_err(|error| format!("NATIVE_MARKDOWN_CHUNKING_INPUT_ERROR: {error}"))?;
    validate_contract_version(
        wire.contract_version,
        "NATIVE_MARKDOWN_CHUNKING_CONTRACT_ERROR",
    )?;
    if wire.chunking_version != MARKDOWN_CHUNKING_VERSION {
        return Err(format!(
            "NATIVE_MARKDOWN_CHUNKING_CONTRACT_ERROR: expected chunking version {MARKDOWN_CHUNKING_VERSION}, found {}",
            wire.chunking_version
        ));
    }
    let policy = ChunkPolicy::new(wire.max_chars, wire.overlap_chars)
        .map_err(|error| format!("NATIVE_MARKDOWN_CHUNKING_INPUT_ERROR: {error}"))?;
    let documents = wire
        .documents
        .iter()
        .map(chunk_document_from_wire)
        .collect::<Result<Vec<_>, _>>()?;
    let batch = ChunkBatch::new(policy, documents)
        .map_err(|error| format!("NATIVE_MARKDOWN_CHUNKING_INPUT_ERROR: {error}"))?;
    let result = chunk_batch(batch)
        .map_err(|error| format!("NATIVE_MARKDOWN_CHUNKING_INVARIANT_ERROR: {error}"))?;
    serde_json::to_vec(&result)
        .map_err(|error| format!("NATIVE_MARKDOWN_CHUNKING_OUTPUT_ERROR: {error}"))
}

pub(crate) fn extract_reference_batch_payload(payload: &[u8]) -> Result<Vec<u8>, String> {
    let wire: ReferenceBatchWire = serde_json::from_slice(payload)
        .map_err(|error| format!("NATIVE_REFERENCE_EXTRACTION_INPUT_ERROR: {error}"))?;
    validate_contract_version(
        wire.contract_version,
        "NATIVE_REFERENCE_EXTRACTION_CONTRACT_ERROR",
    )?;
    if wire.extraction_version != REFERENCE_EXTRACTION_VERSION {
        return Err(format!(
            "NATIVE_REFERENCE_EXTRACTION_CONTRACT_ERROR: expected extraction version {REFERENCE_EXTRACTION_VERSION}, found {}",
            wire.extraction_version
        ));
    }
    let documents = wire
        .documents
        .into_iter()
        .map(reference_document_from_wire)
        .collect::<Result<Vec<_>, _>>()?;
    let batch = ReferenceBatch::new(documents)
        .map_err(|error| format!("NATIVE_REFERENCE_EXTRACTION_INPUT_ERROR: {error}"))?;
    let result = extract_reference_batch(batch)
        .map_err(|error| format!("NATIVE_REFERENCE_EXTRACTION_INVARIANT_ERROR: {error}"))?;
    serde_json::to_vec(&result)
        .map_err(|error| format!("NATIVE_REFERENCE_EXTRACTION_OUTPUT_ERROR: {error}"))
}

fn document_from_wire(wire: DocumentWire) -> Result<DocumentInput, String> {
    let document_id = document_id(wire.document_id, "NATIVE_DOCUMENT_ANALYSIS_INPUT_ERROR")?;
    let relative_path = relative_path(wire.relative_path, "NATIVE_DOCUMENT_ANALYSIS_INPUT_ERROR")?;
    DocumentInput::new(document_id, relative_path, wire.text)
        .map_err(|error| format!("NATIVE_DOCUMENT_ANALYSIS_INPUT_ERROR: {error}"))
}

fn chunk_document_from_wire(wire: &ChunkDocumentWire) -> Result<ChunkDocumentInput<'_>, String> {
    let document_id = document_id(
        wire.document_id.clone(),
        "NATIVE_MARKDOWN_CHUNKING_INPUT_ERROR",
    )?;
    let relative_path = relative_path(
        wire.relative_path.clone(),
        "NATIVE_MARKDOWN_CHUNKING_INPUT_ERROR",
    )?;
    ChunkDocumentInput::new(document_id, relative_path, &wire.title, &wire.content)
        .map_err(|error| format!("NATIVE_MARKDOWN_CHUNKING_INPUT_ERROR: {error}"))
}

fn reference_document_from_wire(
    wire: ReferenceDocumentWire,
) -> Result<ReferenceDocumentInput, String> {
    let note_id = document_id(wire.note_id, "NATIVE_REFERENCE_EXTRACTION_INPUT_ERROR")?;
    let relative_path = relative_path(
        wire.relative_path,
        "NATIVE_REFERENCE_EXTRACTION_INPUT_ERROR",
    )?;
    let frontmatter_edges = wire
        .frontmatter_edges
        .into_iter()
        .map(frontmatter_edge_from_wire)
        .collect::<Result<Vec<_>, _>>()?;
    ReferenceDocumentInput::new(
        note_id,
        relative_path,
        wire.alexandria_root,
        wire.body,
        frontmatter_edges,
    )
    .map_err(|error| format!("NATIVE_REFERENCE_EXTRACTION_INPUT_ERROR: {error}"))
}

fn frontmatter_edge_from_wire(wire: FrontmatterEdgeWire) -> Result<FrontmatterEdgeInput, String> {
    FrontmatterEdgeInput::new(
        wire.target_path,
        wire.target_note_id,
        wire.relation,
        wire.source_field,
    )
    .map_err(|error| format!("NATIVE_REFERENCE_EXTRACTION_INPUT_ERROR: {error}"))
}

pub(crate) fn document_id(value: String, error_code: &str) -> Result<DocumentId, String> {
    DocumentId::new(value).map_err(|error| format!("{error_code}: {error}"))
}

pub(crate) fn relative_path(value: String, error_code: &str) -> Result<RelativeVaultPath, String> {
    RelativeVaultPath::new(value).map_err(|error| format!("{error_code}: {error}"))
}
