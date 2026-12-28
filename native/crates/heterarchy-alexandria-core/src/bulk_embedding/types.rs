//! Shared data contracts, validation bounds, and error types for bulk embedding.

use std::error::Error;
use std::fmt::{Display, Formatter};

use serde::Serialize;

use crate::ComputeContractVersion;
use crate::document_analysis::DocumentId;
use crate::text_compat::trim_python_whitespace;

/// Version of the bulk-embedding preparation and result schema.
pub const BULK_EMBEDDING_VERSION: u16 = 1;

const MAX_ITEMS_PER_REQUEST: usize = 100_000;
const MAX_ITEM_BYTES: usize = 16 * 1024 * 1024;
const MAX_REQUEST_BYTES: usize = 256 * 1024 * 1024;
const MAX_INFERENCE_BATCH_SIZE: usize = 4_096;
const MAX_VECTOR_DIMENSIONS: usize = 65_536;

/// Model-input transformation selected by Python configuration authority.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum EmbeddingInputKind {
    /// Submit the deterministic document text unchanged.
    Plain,
    /// Prefix stripped document text with the multilingual-E5 passage marker.
    E5Passage,
}

/// Exact provider/model identity supplied by the Python effect boundary.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct EmbeddingModelContract {
    /// Stable provider identity.
    pub provider: String,
    /// Stable model identity.
    pub model: String,
    /// Installed provider/runtime version.
    pub provider_version: String,
    /// Pooling mode used by inference.
    pub pooling_mode: String,
    /// Whether the provider emits normalized vectors.
    pub normalize: bool,
    /// Required output dimensions.
    pub dimensions: usize,
    /// Versioned document composition identifier.
    pub document_input_format: String,
    /// Model-specific input transformation.
    pub input_kind: EmbeddingInputKind,
}

impl EmbeddingModelContract {
    fn validate(&self) -> Result<(), BulkEmbeddingError> {
        for (field_name, value) in [
            ("provider", self.provider.as_str()),
            ("model", self.model.as_str()),
            ("provider_version", self.provider_version.as_str()),
            ("pooling_mode", self.pooling_mode.as_str()),
            ("document_input_format", self.document_input_format.as_str()),
        ] {
            if trim_python_whitespace(value).is_empty() {
                return Err(BulkEmbeddingError::invalid_input(format!(
                    "{field_name} must not be blank"
                )));
            }
            if value.contains('\0') {
                return Err(BulkEmbeddingError::invalid_input(format!(
                    "{field_name} must not contain a null byte"
                )));
            }
        }
        if self.dimensions == 0 || self.dimensions > MAX_VECTOR_DIMENSIONS {
            return Err(BulkEmbeddingError::invalid_input(format!(
                "dimensions must be between 1 and {MAX_VECTOR_DIMENSIONS}"
            )));
        }
        Ok(())
    }
}

/// Caller-selected bounded inference batch policy.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct BulkEmbeddingPolicy {
    /// Maximum prepared items in one inference call.
    pub batch_size: usize,
}

impl BulkEmbeddingPolicy {
    /// Create a bounded inference policy.
    ///
    /// # Errors
    ///
    /// Returns an error when the batch size is zero or exceeds the safety bound.
    pub fn new(batch_size: usize) -> Result<Self, BulkEmbeddingError> {
        if batch_size == 0 || batch_size > MAX_INFERENCE_BATCH_SIZE {
            return Err(BulkEmbeddingError::invalid_input(format!(
                "batch_size must be between 1 and {MAX_INFERENCE_BATCH_SIZE}"
            )));
        }
        Ok(Self { batch_size })
    }
}

/// One caller-owned chunk submitted for deterministic embedding preparation.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EmbeddingDocumentInput {
    pub(super) item_id: DocumentId,
    pub(super) content: String,
    pub(super) title: Option<String>,
    pub(super) heading: Option<String>,
}

impl EmbeddingDocumentInput {
    /// Create one bounded document input.
    ///
    /// # Errors
    ///
    /// Returns an error when combined content and metadata exceed the per-item limit.
    pub fn new(
        item_id: DocumentId,
        content: String,
        title: Option<String>,
        heading: Option<String>,
    ) -> Result<Self, BulkEmbeddingError> {
        let byte_count = [
            content.len(),
            title.as_ref().map_or(0, String::len),
            heading.as_ref().map_or(0, String::len),
        ]
        .into_iter()
        .try_fold(0_usize, usize::checked_add)
        .ok_or_else(|| BulkEmbeddingError::invalid_input("embedding item byte count overflow"))?;
        if byte_count > MAX_ITEM_BYTES {
            return Err(BulkEmbeddingError::invalid_input(format!(
                "embedding item {} exceeds the {MAX_ITEM_BYTES} byte limit",
                item_id.as_str()
            )));
        }
        Ok(Self {
            item_id,
            content,
            title,
            heading,
        })
    }

    pub(super) fn byte_count(&self) -> usize {
        self.content.len()
            + self.title.as_ref().map_or(0, String::len)
            + self.heading.as_ref().map_or(0, String::len)
    }
}

/// Validated coarse-grained request for deterministic preparation.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BulkEmbeddingRequest {
    pub(super) model: EmbeddingModelContract,
    pub(super) policy: BulkEmbeddingPolicy,
    pub(super) documents: Vec<EmbeddingDocumentInput>,
    pub(super) source_bytes: usize,
}

impl BulkEmbeddingRequest {
    /// Validate the model contract, cardinality, and total input bytes.
    ///
    /// # Errors
    ///
    /// Returns an error when the request violates a deterministic safety bound.
    pub fn new(
        model: EmbeddingModelContract,
        policy: BulkEmbeddingPolicy,
        documents: Vec<EmbeddingDocumentInput>,
    ) -> Result<Self, BulkEmbeddingError> {
        model.validate()?;
        let source_bytes = documents.iter().try_fold(0_usize, |total, document| {
            total.checked_add(document.byte_count()).ok_or_else(|| {
                BulkEmbeddingError::invalid_input("embedding request byte count overflow")
            })
        })?;
        Self::validate_size(documents.len(), source_bytes)?;
        Ok(Self {
            model,
            policy,
            documents,
            source_bytes,
        })
    }

    /// Check the same request bounds before a binding allocates owned inputs.
    ///
    /// # Errors
    /// Rejects too many documents or a payload over the aggregate byte budget.
    pub fn validate_size(count: usize, bytes: usize) -> Result<(), BulkEmbeddingError> {
        if count > MAX_ITEMS_PER_REQUEST {
            return Err(BulkEmbeddingError::invalid_input(format!(
                "embedding request exceeds the {MAX_ITEMS_PER_REQUEST} item limit"
            )));
        }
        if bytes > MAX_REQUEST_BYTES {
            return Err(BulkEmbeddingError::invalid_input(format!(
                "embedding request exceeds the {MAX_REQUEST_BYTES} byte limit"
            )));
        }
        Ok(())
    }
}

/// One prepared item retaining exact caller order and identity.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct PreparedEmbeddingItem {
    /// Original zero-based request position.
    pub input_index: usize,
    /// Stable caller-owned item identity.
    pub item_id: String,
    /// Metadata-aware document text before model-specific transformation.
    pub document_text: String,
    /// Exact text submitted to the inference runtime.
    pub model_input: String,
}

/// One bounded inference batch.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct PreparedEmbeddingBatch {
    /// Stable zero-based inference sequence.
    pub batch_index: usize,
    /// Ordered prepared items.
    pub items: Vec<PreparedEmbeddingItem>,
}

/// Deterministic preparation metrics excluding runtime inference work.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct BulkEmbeddingPreparationMetrics {
    /// Input item count.
    pub item_count: usize,
    /// Planned inference call count.
    pub batch_count: usize,
    /// Raw content and metadata bytes accepted.
    pub source_bytes: usize,
    /// Metadata-aware document text bytes.
    pub document_text_bytes: usize,
    /// Exact model input bytes.
    pub model_input_bytes: usize,
}

/// Fully prepared inference plan with no model or persistence effects.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct BulkEmbeddingPreparation {
    /// Coarse native contract version.
    pub contract_version: u16,
    /// Bulk embedding schema version.
    pub embedding_version: u16,
    /// Exact caller-selected model contract.
    pub model: EmbeddingModelContract,
    /// Deterministic bounded inference batches.
    pub batches: Vec<PreparedEmbeddingBatch>,
    /// Preparation metrics.
    pub metrics: BulkEmbeddingPreparationMetrics,
}

/// One runtime-owned inference response for an exact prepared batch.
#[derive(Debug, Clone, PartialEq)]
pub struct InferenceBatchOutput {
    /// Batch index copied from the preparation plan.
    pub batch_index: usize,
    /// Ordered vectors corresponding one-to-one with prepared items.
    pub vectors: Vec<Vec<f32>>,
}

impl InferenceBatchOutput {
    /// Construct one raw inference batch result.
    #[must_use]
    pub const fn new(batch_index: usize, vectors: Vec<Vec<f32>>) -> Self {
        Self {
            batch_index,
            vectors,
        }
    }
}

/// One validated vector ready for Python-owned persistence.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct EmbeddingRecord {
    /// Original zero-based request position.
    pub input_index: usize,
    /// Stable caller-owned item identity.
    pub item_id: String,
    /// Finite vector values in provider output order.
    pub vector: Vec<f32>,
    /// Exact vector dimensions.
    pub dimensions: usize,
}

/// Validated inference result metrics.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct BulkEmbeddingResultMetrics {
    /// Validated output vector count.
    pub item_count: usize,
    /// Validated inference batch count.
    pub batch_count: usize,
    /// Exact dimensions per vector.
    pub dimensions: usize,
    /// Total scalar values returned.
    pub vector_value_count: usize,
}

/// Ordered validated vectors with model identity and no persistence effects.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct BulkEmbeddingResult {
    /// Coarse native contract version.
    pub contract_version: u16,
    /// Bulk embedding schema version.
    pub embedding_version: u16,
    /// Exact caller-selected model contract.
    pub model: EmbeddingModelContract,
    /// Ordered validated vectors.
    pub records: Vec<EmbeddingRecord>,
    /// Result metrics.
    pub metrics: BulkEmbeddingResultMetrics,
}

/// Stable typed failure category for preparation or inference validation.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum BulkEmbeddingErrorCode {
    /// Invalid caller input or safety-bound violation.
    InvalidInput,
    /// Runtime output did not preserve required cardinality/order.
    CardinalityMismatch,
    /// Runtime vector dimensions differ from the model contract.
    DimensionMismatch,
    /// Runtime emitted NaN or infinity.
    NonFiniteVector,
    /// A metrics calculation overflowed.
    NumericOverflow,
}

/// Typed scope distinguishing request-, batch-, and item-level embedding errors.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum BulkEmbeddingErrorScope {
    /// Failure applies to the entire embedding request.
    Request,
    /// Failure applies to one inference batch.
    Batch {
        /// Inference batch index.
        batch_index: usize,
    },
    /// Failure applies to one prepared item inside a batch.
    BatchItem {
        /// Inference batch index.
        batch_index: usize,
        /// Original caller input index.
        input_index: usize,
        /// Caller-owned item identity.
        item_id: String,
    },
    /// Failure applies to one flattened record after batch merging.
    Item {
        /// Original caller input index.
        input_index: usize,
        /// Caller-owned item identity.
        item_id: String,
    },
}

/// Structured fail-fast error matching the current Python batch policy.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BulkEmbeddingError {
    /// Stable failure category.
    pub code: BulkEmbeddingErrorCode,
    /// Non-secret diagnostic message.
    pub message: String,
    /// Typed error location scope.
    pub scope: BulkEmbeddingErrorScope,
}

impl Serialize for BulkEmbeddingError {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: serde::Serializer,
    {
        #[derive(Serialize)]
        struct Wire<'a> {
            code: BulkEmbeddingErrorCode,
            message: &'a str,
            batch_index: Option<usize>,
            input_index: Option<usize>,
            item_id: Option<&'a str>,
        }
        let (batch_index, input_index, item_id) = match &self.scope {
            BulkEmbeddingErrorScope::Request => (None, None, None),
            BulkEmbeddingErrorScope::Batch { batch_index } => (Some(*batch_index), None, None),
            BulkEmbeddingErrorScope::BatchItem {
                batch_index,
                input_index,
                item_id,
            } => (
                Some(*batch_index),
                Some(*input_index),
                Some(item_id.as_str()),
            ),
            BulkEmbeddingErrorScope::Item {
                input_index,
                item_id,
            } => (None, Some(*input_index), Some(item_id.as_str())),
        };
        Wire {
            code: self.code,
            message: &self.message,
            batch_index,
            input_index,
            item_id,
        }
        .serialize(serializer)
    }
}

impl BulkEmbeddingError {
    pub(super) fn invalid_input(message: impl Into<String>) -> Self {
        Self {
            code: BulkEmbeddingErrorCode::InvalidInput,
            message: message.into(),
            scope: BulkEmbeddingErrorScope::Request,
        }
    }

    pub(super) fn request(code: BulkEmbeddingErrorCode, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
            scope: BulkEmbeddingErrorScope::Request,
        }
    }

    pub(super) fn batch(
        code: BulkEmbeddingErrorCode,
        message: impl Into<String>,
        batch_index: usize,
    ) -> Self {
        Self {
            code,
            message: message.into(),
            scope: BulkEmbeddingErrorScope::Batch { batch_index },
        }
    }

    pub(super) fn item(
        code: BulkEmbeddingErrorCode,
        message: impl Into<String>,
        batch_index: usize,
        item: &PreparedEmbeddingItem,
    ) -> Self {
        Self {
            code,
            message: message.into(),
            scope: BulkEmbeddingErrorScope::BatchItem {
                batch_index,
                input_index: item.input_index,
                item_id: item.item_id.clone(),
            },
        }
    }

    pub(super) fn flattened_item(
        code: BulkEmbeddingErrorCode,
        message: impl Into<String>,
        input_index: usize,
        item_id: String,
    ) -> Self {
        Self {
            code,
            message: message.into(),
            scope: BulkEmbeddingErrorScope::Item {
                input_index,
                item_id,
            },
        }
    }
}

impl Display for BulkEmbeddingError {
    fn fmt(&self, formatter: &mut Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(&self.message)
    }
}

impl Error for BulkEmbeddingError {}

pub(super) const fn current_contract_version() -> u16 {
    ComputeContractVersion::CURRENT.value()
}
