//! Strict JSON wire for prepare -> `FastEmbed` inference -> finalize in one native call.

use heterarchy_alexandria_core::bulk_embedding::{
    BULK_EMBEDDING_VERSION, BulkEmbeddingPolicy, BulkEmbeddingPreparation, BulkEmbeddingRequest,
    EmbeddingDocumentInput, EmbeddingInputKind, EmbeddingModelContract, InferenceBatchOutput,
    finalize_embedding_batch, prepare_embedding_batch,
};
use heterarchy_alexandria_core::document_analysis::DocumentId;
use serde::Deserialize;

pub(crate) const EMBEDDING_RUNTIME_CONTRACT_VERSION: u16 = 4;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct BulkEmbeddingRuntimeWire {
    contract_version: u16,
    embedding_version: u16,
    runtime: RuntimeConfigWire,
    request: BulkEmbeddingRequestWire,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct RuntimeConfigWire {
    version: u16,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct BulkEmbeddingRequestWire {
    model: EmbeddingModelWire,
    batch_size: usize,
    documents: Vec<EmbeddingDocumentWire>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct EmbeddingModelWire {
    provider: String,
    model: String,
    provider_version: String,
    pooling_mode: String,
    normalize: bool,
    dimensions: usize,
    document_input_format: String,
    input_kind: String,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct EmbeddingDocumentWire {
    item_id: String,
    content: String,
    title: Option<String>,
    heading: Option<String>,
}

/// Prepare, run caller-supplied inference, and finalize one bulk embedding JSON payload.
///
/// Preparation and finalization execute outside any session inference lock; only the
/// `infer` callback interacts with the inference runtime.
pub(crate) fn run_bulk_embedding_payload_with<F>(
    payload: &[u8],
    infer: F,
) -> Result<Vec<u8>, String>
where
    F: FnOnce(&BulkEmbeddingPreparation, usize) -> Result<Vec<InferenceBatchOutput>, String>,
{
    let wire: BulkEmbeddingRuntimeWire = serde_json::from_slice(payload)
        .map_err(|error| format!("NATIVE_BULK_EMBEDDING_INPUT_ERROR: {error}"))?;
    validate_versions(wire.contract_version, wire.embedding_version)?;
    validate_runtime_version(wire.runtime.version)?;
    let batch_size = wire.request.batch_size;
    let request = request_from_wire(wire.request)?;
    let preparation = prepare_embedding_batch(request)
        .map_err(|error| format!("NATIVE_BULK_EMBEDDING_INPUT_ERROR: {error}"))?;
    let inference_batches = infer(&preparation, batch_size)?;
    let result = finalize_embedding_batch(preparation, inference_batches)
        .map_err(|error| format!("NATIVE_BULK_EMBEDDING_RESULT_ERROR: {error}"))?;
    serde_json::to_vec(&result)
        .map_err(|error| format!("NATIVE_BULK_EMBEDDING_OUTPUT_ERROR: {error}"))
}

fn validate_versions(contract_version: u16, embedding_version: u16) -> Result<(), String> {
    crate::validate_contract_version(contract_version, "NATIVE_BULK_EMBEDDING_CONTRACT_ERROR")?;
    if embedding_version != BULK_EMBEDDING_VERSION {
        return Err(format!(
            "NATIVE_BULK_EMBEDDING_CONTRACT_ERROR: expected embedding version {BULK_EMBEDDING_VERSION}, found {embedding_version}"
        ));
    }
    Ok(())
}

fn validate_runtime_version(runtime_version: u16) -> Result<(), String> {
    if runtime_version != EMBEDDING_RUNTIME_CONTRACT_VERSION {
        return Err(format!(
            "NATIVE_BULK_EMBEDDING_CONTRACT_ERROR: expected embedding runtime version {EMBEDDING_RUNTIME_CONTRACT_VERSION}, found {runtime_version}"
        ));
    }
    Ok(())
}

fn request_from_wire(wire: BulkEmbeddingRequestWire) -> Result<BulkEmbeddingRequest, String> {
    let policy = BulkEmbeddingPolicy::new(wire.batch_size)
        .map_err(|error| format!("NATIVE_BULK_EMBEDDING_INPUT_ERROR: {error}"))?;
    let model = model_from_wire(wire.model)?;
    let documents = wire
        .documents
        .into_iter()
        .map(document_from_wire)
        .collect::<Result<Vec<_>, _>>()?;
    BulkEmbeddingRequest::new(model, policy, documents)
        .map_err(|error| format!("NATIVE_BULK_EMBEDDING_INPUT_ERROR: {error}"))
}

fn model_from_wire(wire: EmbeddingModelWire) -> Result<EmbeddingModelContract, String> {
    let input_kind = match wire.input_kind.as_str() {
        "plain" => EmbeddingInputKind::Plain,
        "e5_passage" => EmbeddingInputKind::E5Passage,
        other => {
            return Err(format!(
                "NATIVE_BULK_EMBEDDING_INPUT_ERROR: unknown embedding input kind {other}"
            ));
        }
    };
    Ok(EmbeddingModelContract {
        provider: wire.provider,
        model: wire.model,
        provider_version: wire.provider_version,
        pooling_mode: wire.pooling_mode,
        normalize: wire.normalize,
        dimensions: wire.dimensions,
        document_input_format: wire.document_input_format,
        input_kind,
    })
}

fn document_from_wire(wire: EmbeddingDocumentWire) -> Result<EmbeddingDocumentInput, String> {
    let item_id = DocumentId::new(wire.item_id)
        .map_err(|error| format!("NATIVE_BULK_EMBEDDING_INPUT_ERROR: {error}"))?;
    EmbeddingDocumentInput::new(item_id, wire.content, wire.title, wire.heading)
        .map_err(|error| format!("NATIVE_BULK_EMBEDDING_INPUT_ERROR: {error}"))
}

#[cfg(test)]
mod tests {
    use heterarchy_alexandria_core::bulk_embedding::InferenceBatchOutput;

    use super::{run_bulk_embedding_payload_with, validate_runtime_version};

    #[test]
    fn rejects_runtime_version_two_for_an_owned_session() {
        let result = validate_runtime_version(2);
        let Err(error) = result else {
            unreachable!("runtime version two must fail before model inference");
        };
        assert!(error.contains("expected embedding runtime version 4, found 2"));
        assert!(validate_runtime_version(4).is_ok());
    }

    #[test]
    fn prepares_and_finalizes_payload_around_inference_callback() {
        let payload = br#"{
            "contract_version": 1,
            "embedding_version": 1,
            "runtime": {"version": 4},
            "request": {
                "model": {
                    "provider": "FASTEMBED_LOCAL",
                    "model": "intfloat/multilingual-e5-small",
                    "provider_version": "5.17.4",
                    "pooling_mode": "mean",
                    "normalize": true,
                    "dimensions": 2,
                    "document_input_format": "metadata-v1+e5-passage-prefix-v1",
                    "input_kind": "e5_passage"
                },
                "batch_size": 1,
                "documents": [
                    {"item_id": "doc-0", "content": "alpha", "title": null, "heading": null},
                    {"item_id": "doc-1", "content": "beta", "title": null, "heading": null}
                ]
            }
        }"#;
        let mut observed_batch_count = 0_usize;
        let encoded = run_bulk_embedding_payload_with(payload, |preparation, batch_size| {
            assert_eq!(batch_size, 1);
            observed_batch_count = preparation.batches.len();
            Ok(preparation
                .batches
                .iter()
                .map(|batch| {
                    InferenceBatchOutput::new(
                        batch.batch_index,
                        batch
                            .items
                            .iter()
                            .map(|_| vec![0.25_f32, 0.75_f32])
                            .collect(),
                    )
                })
                .collect())
        });
        let Ok(bytes) = encoded else {
            unreachable!("valid bulk embedding wire payload must encode");
        };
        assert_eq!(observed_batch_count, 2);
        let parsed: serde_json::Value = match serde_json::from_slice(&bytes) {
            Ok(value) => value,
            Err(error) => unreachable!("encoded bulk response must be valid JSON: {error}"),
        };
        assert_eq!(parsed["metrics"]["item_count"], 2);
        assert_eq!(parsed["metrics"]["batch_count"], 2);
    }
}
