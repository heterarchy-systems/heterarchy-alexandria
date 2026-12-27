//! Typed deterministic preparation and validation for bulk embedding inference.

mod finalization;
mod preparation;
mod types;

pub use finalization::finalize_embedding_batch;
pub use preparation::prepare_embedding_batch;
pub use types::{
    BULK_EMBEDDING_VERSION, BulkEmbeddingError, BulkEmbeddingErrorCode, BulkEmbeddingErrorScope,
    BulkEmbeddingPolicy, BulkEmbeddingPreparation, BulkEmbeddingPreparationMetrics,
    BulkEmbeddingRequest, BulkEmbeddingResult, BulkEmbeddingResultMetrics, EmbeddingDocumentInput,
    EmbeddingInputKind, EmbeddingModelContract, EmbeddingRecord, InferenceBatchOutput,
    PreparedEmbeddingBatch, PreparedEmbeddingItem,
};

#[cfg(test)]
mod tests {
    use super::{
        BulkEmbeddingErrorCode, BulkEmbeddingErrorScope, BulkEmbeddingPolicy, BulkEmbeddingRequest,
        EmbeddingDocumentInput, EmbeddingInputKind, EmbeddingModelContract, InferenceBatchOutput,
        finalize_embedding_batch, prepare_embedding_batch,
    };
    use crate::document_analysis::DocumentId;

    fn model(input_kind: EmbeddingInputKind) -> EmbeddingModelContract {
        EmbeddingModelContract {
            provider: "FASTEMBED_LOCAL".to_owned(),
            model: "intfloat/multilingual-e5-small".to_owned(),
            provider_version: "0.8.0".to_owned(),
            pooling_mode: "mean".to_owned(),
            normalize: true,
            dimensions: 3,
            document_input_format: "metadata-v1+e5-passage-prefix-v1".to_owned(),
            input_kind,
        }
    }

    fn document(
        item_id: &str,
        content: &str,
        title: Option<&str>,
        heading: Option<&str>,
    ) -> EmbeddingDocumentInput {
        let document_id = match DocumentId::new(item_id.to_owned()) {
            Ok(value) => value,
            Err(error) => unreachable!("test item id must be valid: {error}"),
        };
        match EmbeddingDocumentInput::new(
            document_id,
            content.to_owned(),
            title.map(str::to_owned),
            heading.map(str::to_owned),
        ) {
            Ok(value) => value,
            Err(error) => unreachable!("test document must be valid: {error}"),
        }
    }

    fn policy(batch_size: usize) -> BulkEmbeddingPolicy {
        match BulkEmbeddingPolicy::new(batch_size) {
            Ok(value) => value,
            Err(error) => unreachable!("test policy must be valid: {error}"),
        }
    }

    #[test]
    fn rejects_dimension_and_non_finite_runtime_outputs() {
        let request = match BulkEmbeddingRequest::new(
            model(EmbeddingInputKind::Plain),
            policy(1),
            vec![document("chunk-1", "one", None, None)],
        ) {
            Ok(value) => value,
            Err(error) => unreachable!("valid preparation request failed: {error}"),
        };
        let prepared = match prepare_embedding_batch(request.clone()) {
            Ok(value) => value,
            Err(error) => unreachable!("valid preparation failed: {error}"),
        };
        let Err(dimension_error) = finalize_embedding_batch(
            prepared,
            vec![InferenceBatchOutput::new(0, vec![vec![1.0, 2.0]])],
        ) else {
            unreachable!("wrong dimensions must fail");
        };
        assert_eq!(
            dimension_error.code,
            BulkEmbeddingErrorCode::DimensionMismatch
        );

        let prepared = match prepare_embedding_batch(request) {
            Ok(value) => value,
            Err(error) => unreachable!("valid preparation failed: {error}"),
        };
        let Err(finite_error) = finalize_embedding_batch(
            prepared,
            vec![InferenceBatchOutput::new(0, vec![vec![1.0, f32::NAN, 3.0]])],
        ) else {
            unreachable!("non-finite vector must fail");
        };
        assert_eq!(finite_error.code, BulkEmbeddingErrorCode::NonFiniteVector);
        assert!(matches!(
            finite_error.scope,
            BulkEmbeddingErrorScope::BatchItem { ref item_id, .. }
                | BulkEmbeddingErrorScope::Item { ref item_id, .. } if item_id == "chunk-1"
        ));
    }
}
