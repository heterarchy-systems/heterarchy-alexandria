//! Provider-owned initialized multilingual-E5 inference session and fair lock scheduling.

use std::env;
use std::ffi::OsStr;
use std::sync::{Condvar, Mutex};

use crate::bulk_embedding_runtime_wire::{
    EmbeddingModelWire, extract_documents, prepare_documents,
};
use fastembed::{
    InitOptionsUserDefined, OwnedFloatTensorInitializer, Pooling, PreparedTextEmbedding,
    QuantizationMode, TextEmbedding, TokenizerFiles,
};
use heterarchy_alexandria_core::bulk_embedding::{
    BulkEmbeddingPreparation, EmbeddingInputKind, InferenceBatchOutput, finalize_embedding_batch,
};
use heterarchy_alexandria_core::onnx_initializer_projection::{
    InitializerRegistration, project_embedded_float_initializers,
};
use heterarchy_alexandria_model_buffer::ModelBuffer;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

const PROVIDER_NAME: &str = "FASTEMBED_LOCAL";
const MODEL_NAME: &str = "intfloat/multilingual-e5-small";
const DIMENSIONS: usize = 384;
const MAX_LENGTH: usize = 512;
const POOLING_MODE: &str = "mean";
const E5_DOCUMENT_FORMAT_SUFFIX: &str = "+e5-passage-prefix-v1";
const E5_QUERY_PREFIX: &str = "query: ";
const ORT_LOAD_CONFIG_FROM_MODEL_ENV: &str = "ORT_LOAD_CONFIG_FROM_MODEL";
const UNSUPPORTED_ORT_LOAD_CONFIG_ERROR: &str = "NATIVE_EMBEDDING_RUNTIME_ERROR: FastEmbed multilingual-e5-small preparation failed: ORT_LOAD_CONFIG_FROM_MODEL must be unset or 0";
const IN_MEMORY_PREPARATION_ERROR_PREFIX: &str =
    "NATIVE_EMBEDDING_RUNTIME_ERROR: FastEmbed multilingual-e5-small in-memory preparation failed";
const PROJECTED_PREPARATION_ERROR_PREFIX: &str =
    "NATIVE_EMBEDDING_RUNTIME_ERROR: FastEmbed projected multilingual-e5-small preparation failed";
const QUERY_LOCK_POISONED_ERROR: &str =
    "NATIVE_QUERY_EMBEDDING_RUNTIME_ERROR: embedding session lock poisoned";
const BULK_LOCK_POISONED_ERROR: &str =
    "NATIVE_BULK_EMBEDDING_RUNTIME_ERROR: embedding session lock poisoned";

#[derive(Debug, Default)]
struct GateSchedule {
    in_use: bool,
    waiting_queries: usize,
}

/// Fair inference gate that releases between bulk sub-batches and prioritizes interactive queries.
///
/// The scheduling mutex is never held while running model inference, preventing deadlock and
/// eliminating unfair OS mutex barging across back-to-back bulk inference batches.
struct InferenceGate<T> {
    schedule: Mutex<GateSchedule>,
    available: Condvar,
    resource: Mutex<T>,
}

struct ActiveInferenceGuard<'gate> {
    schedule: &'gate Mutex<GateSchedule>,
    available: &'gate Condvar,
}

impl Drop for ActiveInferenceGuard<'_> {
    fn drop(&mut self) {
        let mut state = match self.schedule.lock() {
            Ok(guard) => guard,
            Err(poisoned) => poisoned.into_inner(),
        };
        state.in_use = false;
        drop(state);
        self.available.notify_all();
    }
}

impl<T> InferenceGate<T> {
    fn new(resource: T) -> Self {
        Self {
            schedule: Mutex::new(GateSchedule::default()),
            available: Condvar::new(),
            resource: Mutex::new(resource),
        }
    }

    fn ensure_not_poisoned(&self, poison_error: &str) -> Result<(), String> {
        if self.schedule.is_poisoned() || self.resource.is_poisoned() {
            return Err(poison_error.to_owned());
        }
        Ok(())
    }

    fn with_query<R>(
        &self,
        poison_error: &str,
        operation: impl FnOnce(&mut T) -> Result<R, String>,
    ) -> Result<R, String> {
        let _active = self.acquire_query(poison_error)?;
        let mut guard = self.resource.lock().map_err(|_| poison_error.to_owned())?;
        operation(&mut guard)
    }

    fn with_bulk<R>(
        &self,
        poison_error: &str,
        operation: impl FnOnce(&mut T) -> Result<R, String>,
    ) -> Result<R, String> {
        let _active = self.acquire_bulk(poison_error)?;
        let mut guard = self.resource.lock().map_err(|_| poison_error.to_owned())?;
        operation(&mut guard)
    }

    fn acquire_query(&self, poison_error: &str) -> Result<ActiveInferenceGuard<'_>, String> {
        let mut state = self.schedule.lock().map_err(|_| poison_error.to_owned())?;
        state.waiting_queries = state.waiting_queries.saturating_add(1);
        while state.in_use {
            match self.available.wait(state) {
                Ok(next) => state = next,
                Err(poisoned) => {
                    let mut recovered = poisoned.into_inner();
                    recovered.waiting_queries = recovered.waiting_queries.saturating_sub(1);
                    drop(recovered);
                    return Err(poison_error.to_owned());
                }
            }
        }
        state.waiting_queries = state.waiting_queries.saturating_sub(1);
        state.in_use = true;
        drop(state);
        Ok(ActiveInferenceGuard {
            schedule: &self.schedule,
            available: &self.available,
        })
    }

    fn acquire_bulk(&self, poison_error: &str) -> Result<ActiveInferenceGuard<'_>, String> {
        let mut state = self.schedule.lock().map_err(|_| poison_error.to_owned())?;
        while state.in_use || state.waiting_queries > 0 {
            state = self
                .available
                .wait(state)
                .map_err(|_| poison_error.to_owned())?;
        }
        state.in_use = true;
        drop(state);
        Ok(ActiveInferenceGuard {
            schedule: &self.schedule,
            available: &self.available,
        })
    }
}

/// Provider-owned initialized multilingual-E5 inference session.
#[pyclass(frozen, module = "heterarchy_alexandria_native")]
pub(crate) struct MultilingualE5Session {
    gate: Option<InferenceGate<TextEmbedding>>,
}

impl Drop for MultilingualE5Session {
    fn drop(&mut self) {
        // Freeing ORT weights takes hundreds of milliseconds. At interpreter shutdown
        // try_attach can decline and the owned gate then drops with the closure.
        let gate = self.gate.take();
        let _ = Python::try_attach(|py| py.detach(move || drop(gate)));
    }
}

impl MultilingualE5Session {
    fn gate(&self) -> Result<&InferenceGate<TextEmbedding>, String> {
        self.gate
            .as_ref()
            .ok_or_else(|| "embedding session already released".to_owned())
    }
}

#[pymethods]
impl MultilingualE5Session {
    /// Embed one query using the exact E5-prefixed input supplied by Python.
    fn embed_query(&self, python: Python<'_>, query_input: &str) -> PyResult<Vec<f32>> {
        python
            .detach(|| {
                validate_query_input(query_input)?;
                self.gate()?.with_query(QUERY_LOCK_POISONED_ERROR, |model| {
                    infer_validated_query_input(model, query_input)
                })
            })
            .map_err(PyValueError::new_err)
    }

    /// Return owned document IDs and vectors in validated input order.
    fn embed_documents(
        &self,
        python: Python<'_>,
        model: EmbeddingModelWire,
        documents: &Bound<'_, pyo3::types::PySequence>,
        batch_size: usize,
    ) -> PyResult<Vec<(String, Vec<f32>)>> {
        let documents = extract_documents(documents)?;
        python
            .detach(move || {
                let preparation = prepare_documents(model, documents, batch_size)?;
                let outputs = infer_prepared_batches_with_gate(
                    &preparation,
                    self.gate()?,
                    batch_size,
                    |model, inputs, size| model.embed(inputs, Some(size)).map_err(|_| ()),
                )?;
                let result = finalize_embedding_batch(preparation, outputs)
                    .map_err(|error| format!("NATIVE_BULK_EMBEDDING_RESULT_ERROR: {error}"))?;
                Ok::<_, String>(
                    result
                        .records
                        .into_iter()
                        .map(|row| (row.item_id, row.vector))
                        .collect(),
                )
            })
            .map_err(PyValueError::new_err)
    }
}

/// Run bounded multilingual-E5 inference per sub-batch, releasing the lock between batches.
///
/// Model contract validation, batch input collection, and output assembly all occur outside
/// the model mutex so concurrent real-time queries can interleave cleanly between sub-batches.
fn infer_prepared_batches_with_gate<T, F>(
    preparation: &BulkEmbeddingPreparation,
    gate: &InferenceGate<T>,
    batch_size: usize,
    mut embed_batch: F,
) -> Result<Vec<InferenceBatchOutput>, String>
where
    F: FnMut(&mut T, Vec<&str>, usize) -> Result<Vec<Vec<f32>>, ()>,
{
    validate_model_contract(preparation)?;
    if preparation.batches.is_empty() {
        gate.ensure_not_poisoned(BULK_LOCK_POISONED_ERROR)?;
        return Ok(Vec::new());
    }
    let mut outputs = Vec::with_capacity(preparation.batches.len());
    for batch in &preparation.batches {
        let model_inputs = batch
            .items
            .iter()
            .map(|item| item.model_input.as_str())
            .collect::<Vec<_>>();
        let batch_index = batch.batch_index;
        let vectors = gate.with_bulk(BULK_LOCK_POISONED_ERROR, |model| {
            embed_batch(model, model_inputs, batch_size).map_err(|()| {
                format!(
                    "NATIVE_BULK_EMBEDDING_INFERENCE_ERROR: FastEmbed failed for batch {batch_index}"
                )
            })
        })?;
        outputs.push(InferenceBatchOutput::new(batch_index, vectors));
    }
    Ok(outputs)
}

fn infer_validated_query_input(
    model: &mut TextEmbedding,
    query_input: &str,
) -> Result<Vec<f32>, String> {
    let vectors = model
        .embed([query_input], Some(1))
        .map_err(|_| "NATIVE_QUERY_EMBEDDING_INFERENCE_ERROR: FastEmbed query failed".to_owned())?;
    let mut vectors = vectors.into_iter();
    let vector = vectors.next().ok_or_else(|| {
        "NATIVE_QUERY_EMBEDDING_INFERENCE_ERROR: FastEmbed returned no query vector".to_owned()
    })?;
    if vectors.next().is_some() || vector.len() != DIMENSIONS {
        return Err(
            "NATIVE_QUERY_EMBEDDING_INFERENCE_ERROR: FastEmbed returned an unexpected query shape"
                .to_owned(),
        );
    }
    Ok(vector)
}

fn validate_query_input(query_input: &str) -> Result<(), String> {
    if !query_input.starts_with(E5_QUERY_PREFIX) {
        return Err(
            "NATIVE_QUERY_EMBEDDING_CONTRACT_ERROR: multilingual-e5-small query input must start with `query: `"
                .to_owned(),
        );
    }
    Ok(())
}

pub(super) fn prepare_session(
    onnx: ModelBuffer,
    threads: usize,
) -> Result<PreparedTextEmbedding, String> {
    validate_ort_load_config_from_model(env::var_os(ORT_LOAD_CONFIG_FROM_MODEL_ENV).as_deref())?;
    let projection = project_embedded_float_initializers(onnx.as_ref()).map_err(|error| {
        format!(
            "NATIVE_EMBEDDING_RUNTIME_INPUT_ERROR: invalid ONNX initializer projection: {}",
            error.code()
        )
    })?;
    let options = InitOptionsUserDefined::new()
        .with_max_length(MAX_LENGTH)
        .with_intra_threads(threads);
    let Some(projection) = projection else {
        return TextEmbedding::prepare_from_user_defined_onnx(
            onnx,
            options,
            Some(Pooling::Mean),
            QuantizationMode::None,
            None,
        )
        .map_err(|error| {
            format_ort_preparation_error(IN_MEMORY_PREPARATION_ERROR_PREFIX, &format!("{error:#}"))
        });
    };

    let initializers = projection
        .initializers()
        .iter()
        .map(|initializer| {
            OwnedFloatTensorInitializer::from_raw_data(
                initializer.name(),
                initializer.dimensions(),
                initializer.raw_data(),
            )
            .map_err(|_| {
                "NATIVE_EMBEDDING_RUNTIME_INPUT_ERROR: FLOAT initializer construction failed"
                    .to_owned()
            })
        })
        .collect::<Result<Vec<_>, _>>()?;
    projection
        .validate_registrations(
            initializers
                .iter()
                .map(|initializer| InitializerRegistration {
                    name: initializer.name(),
                    dimensions: initializer.dimensions(),
                    data_type: initializer.data_type(),
                }),
        )
        .map_err(|error| {
            format!(
                "NATIVE_EMBEDDING_RUNTIME_INPUT_ERROR: initializer registrations are invalid: {}",
                error.code()
            )
        })?;

    let projected_onnx = projection.into_model_bytes();
    drop(onnx);
    TextEmbedding::prepare_from_projected_user_defined_onnx(
        projected_onnx,
        options,
        Some(Pooling::Mean),
        QuantizationMode::None,
        None,
        initializers,
    )
    .map_err(|error| {
        format_ort_preparation_error(PROJECTED_PREPARATION_ERROR_PREFIX, &format!("{error:#}"))
    })
}

fn validate_ort_load_config_from_model(value: Option<&OsStr>) -> Result<(), String> {
    if value.is_none_or(|raw| raw == "0") {
        return Ok(());
    }
    Err(UNSUPPORTED_ORT_LOAD_CONFIG_ERROR.to_owned())
}

fn format_ort_preparation_error(prefix: &str, raw_error: &str) -> String {
    let reason = classify_ort_preparation_error(raw_error);
    format!("{prefix}: {reason}")
}

fn classify_ort_preparation_error(raw_error: &str) -> &'static str {
    let normalized = raw_error.to_ascii_lowercase();
    if normalized.contains("ort_load_config_from_model") {
        return "invalid ORT_LOAD_CONFIG_FROM_MODEL environment setting";
    }
    if contains_any(
        &normalized,
        &[
            "external initializer",
            "external_initializer",
            "addexternalinitializer",
            "addinitializer",
            "external data",
            "external_data",
        ],
    ) {
        return "external initializer registration failed";
    }
    if contains_any(
        &normalized,
        &[
            "session options",
            "session option",
            "session_option",
            "session config",
            "config entry",
            "intra_op",
            "intra-op",
            "optimization level",
            "execution provider",
        ],
    ) {
        return "session options rejected";
    }
    if contains_any(
        &normalized,
        &[
            "protobuf",
            "invalid_graph",
            "invalid graph",
            "invalidgraph",
            "invalid_model",
            "invalid model",
            "model_load_failed",
            "load model",
            "modelproto",
            "model proto",
            "opset",
            "ir_version",
            "ir version",
            "invalid onnx",
            "unsupported model",
        ],
    ) {
        return "invalid ONNX graph or protobuf";
    }
    "ONNX Runtime session error"
}

fn contains_any(haystack: &str, needles: &[&str]) -> bool {
    needles.iter().any(|needle| haystack.contains(needle))
}

pub(super) fn initialize_session(
    prepared: PreparedTextEmbedding,
    tokenizer: Vec<u8>,
    config: Vec<u8>,
    special_tokens_map: Vec<u8>,
    tokenizer_config: Vec<u8>,
) -> Result<MultilingualE5Session, String> {
    let model = prepared
        .finish(TokenizerFiles {
            tokenizer_file: tokenizer,
            config_file: config,
            special_tokens_map_file: special_tokens_map,
            tokenizer_config_file: tokenizer_config,
        })
        .map_err(|_| {
            "NATIVE_EMBEDDING_RUNTIME_ERROR: FastEmbed multilingual-e5-small in-memory initialization failed"
                .to_owned()
        })?;
    Ok(MultilingualE5Session {
        gate: Some(InferenceGate::new(model)),
    })
}

fn validate_model_contract(preparation: &BulkEmbeddingPreparation) -> Result<(), String> {
    let model = &preparation.model;
    if model.provider != PROVIDER_NAME {
        return Err(format!(
            "NATIVE_BULK_EMBEDDING_CONTRACT_ERROR: expected provider {PROVIDER_NAME}, found {}",
            model.provider
        ));
    }
    if model.model != MODEL_NAME {
        return Err(format!(
            "NATIVE_BULK_EMBEDDING_CONTRACT_ERROR: expected model {MODEL_NAME}, found {}",
            model.model
        ));
    }
    if model.pooling_mode != POOLING_MODE {
        return Err(format!(
            "NATIVE_BULK_EMBEDDING_CONTRACT_ERROR: expected pooling mode {POOLING_MODE}, found {}",
            model.pooling_mode
        ));
    }
    if !model.normalize {
        return Err(
            "NATIVE_BULK_EMBEDDING_CONTRACT_ERROR: multilingual-e5-small requires normalized vectors"
                .to_owned(),
        );
    }
    if model.dimensions != DIMENSIONS {
        return Err(format!(
            "NATIVE_BULK_EMBEDDING_CONTRACT_ERROR: expected {DIMENSIONS} dimensions, found {}",
            model.dimensions
        ));
    }
    if model.input_kind != EmbeddingInputKind::E5Passage {
        return Err(
            "NATIVE_BULK_EMBEDDING_CONTRACT_ERROR: multilingual-e5-small requires e5_passage input"
                .to_owned(),
        );
    }
    if !model
        .document_input_format
        .ends_with(E5_DOCUMENT_FORMAT_SUFFIX)
    {
        return Err(format!(
            "NATIVE_BULK_EMBEDDING_CONTRACT_ERROR: document input format must end with {E5_DOCUMENT_FORMAT_SUFFIX}"
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use std::ffi::OsStr;
    #[cfg(unix)]
    use std::os::unix::ffi::OsStrExt;
    use std::sync::{Arc, Barrier};
    use std::thread;

    use heterarchy_alexandria_core::bulk_embedding::{
        BulkEmbeddingPolicy, BulkEmbeddingRequest, EmbeddingDocumentInput, EmbeddingModelContract,
        prepare_embedding_batch,
    };
    use heterarchy_alexandria_core::document_analysis::DocumentId;

    use super::{
        BULK_LOCK_POISONED_ERROR, DIMENSIONS, IN_MEMORY_PREPARATION_ERROR_PREFIX, InferenceGate,
        MODEL_NAME, PROJECTED_PREPARATION_ERROR_PREFIX, PROVIDER_NAME, QUERY_LOCK_POISONED_ERROR,
        UNSUPPORTED_ORT_LOAD_CONFIG_ERROR, format_ort_preparation_error,
        infer_prepared_batches_with_gate, validate_model_contract,
        validate_ort_load_config_from_model, validate_query_input,
    };

    #[test]
    fn rejects_wrong_dimensions_before_model_initialization() {
        let preparation = preparation(PROVIDER_NAME, MODEL_NAME, DIMENSIONS - 1, true);
        let result = validate_model_contract(&preparation);
        let Err(error) = result else {
            unreachable!("dimension mismatch must fail before runtime initialization");
        };
        assert!(error.contains("expected 384 dimensions"));
    }

    #[test]
    fn rejects_disabled_normalization_before_model_initialization() {
        let preparation = preparation(PROVIDER_NAME, MODEL_NAME, DIMENSIONS, false);
        let result = validate_model_contract(&preparation);
        let Err(error) = result else {
            unreachable!("disabled normalization must fail before runtime initialization");
        };
        assert!(error.contains("requires normalized vectors"));
    }

    #[test]
    fn rejects_query_input_without_e5_prefix_before_model_initialization() {
        let result = validate_query_input("plain query");
        let Err(error) = result else {
            unreachable!("query input without the E5 prefix must fail");
        };
        assert!(error.contains("must start with `query: `"));
    }

    #[test]
    fn bulk_batches_release_lock_and_yield_to_concurrent_query_between_batches() {
        let prep = multi_batch_preparation(4, 1);
        let gate = Arc::new(InferenceGate::new(Vec::<String>::new()));
        let entered_batch_zero = Arc::new(Barrier::new(2));
        let query_registered = Arc::new(Barrier::new(2));

        let gate_for_query = Arc::clone(&gate);
        let entered_for_query = Arc::clone(&entered_batch_zero);
        let registered_for_query = Arc::clone(&query_registered);

        let query_handle = thread::spawn(move || {
            entered_for_query.wait();
            // Wait until the query waiter is queued before letting batch 0 finish.
            let state_probe = Arc::clone(&gate_for_query);
            let waiter = thread::spawn(move || {
                loop {
                    let queued = match state_probe.schedule.lock() {
                        Ok(guard) => guard.waiting_queries > 0,
                        Err(_) => false,
                    };
                    if queued {
                        break;
                    }
                    thread::yield_now();
                }
                registered_for_query.wait();
            });
            let result = gate_for_query.with_query(QUERY_LOCK_POISONED_ERROR, |log| {
                log.push("query".to_owned());
                Ok(vec![1.0_f32; DIMENSIONS])
            });
            if waiter.join().is_err() {
                unreachable!("waiter probe thread must not panic");
            }
            result
        });

        let mut seen_batches = 0_usize;
        let bulk_result = infer_prepared_batches_with_gate(&prep, &gate, 1, |log, inputs, _| {
            let index = seen_batches;
            seen_batches += 1;
            log.push(format!("bulk:{index}"));
            if index == 0 {
                entered_batch_zero.wait();
                query_registered.wait();
            }
            Ok(inputs
                .into_iter()
                .map(|_| vec![0.5_f32; DIMENSIONS])
                .collect())
        });

        let Ok(outputs) = bulk_result else {
            unreachable!("bulk inference across batches must succeed");
        };
        assert_eq!(outputs.len(), 4);

        let Ok(query_result) = query_handle.join() else {
            unreachable!("query thread must not panic");
        };
        assert!(query_result.is_ok());

        let log = match gate.resource.lock() {
            Ok(guard) => guard.clone(),
            Err(_) => unreachable!("test gate must not be poisoned"),
        };
        assert_eq!(log, vec!["bulk:0", "query", "bulk:1", "bulk:2", "bulk:3"]);
    }

    #[test]
    fn validation_fails_without_blocking_on_busy_gate() {
        let invalid_prep = preparation(PROVIDER_NAME, MODEL_NAME, DIMENSIONS - 1, true);
        let gate = Arc::new(InferenceGate::new(()));
        let locked = Arc::new(Barrier::new(2));
        let release = Arc::new(Barrier::new(2));

        let gate_bg = Arc::clone(&gate);
        let locked_bg = Arc::clone(&locked);
        let release_bg = Arc::clone(&release);
        let holder = thread::spawn(move || {
            let _ = gate_bg.with_bulk(BULK_LOCK_POISONED_ERROR, |()| {
                locked_bg.wait();
                release_bg.wait();
                Ok(())
            });
        });

        locked.wait();
        let error =
            infer_prepared_batches_with_gate(&invalid_prep, &gate, 16, |(), _, _| Ok(vec![]));
        assert!(error.is_err());
        release.wait();
        if holder.join().is_err() {
            unreachable!("holder thread must not panic");
        }
    }

    #[test]
    fn ort_load_config_from_model_allows_unset_and_exact_zero() {
        assert_eq!(validate_ort_load_config_from_model(None), Ok(()));
        assert_eq!(
            validate_ort_load_config_from_model(Some(OsStr::new("0"))),
            Ok(())
        );
    }

    #[test]
    fn ort_load_config_from_model_rejects_unsupported_values() {
        for invalid in ["null", "NULL", "1", "", "0 ", " 0", "0\n", "false", "true"] {
            assert_eq!(
                validate_ort_load_config_from_model(Some(OsStr::new(invalid))),
                Err(UNSUPPORTED_ORT_LOAD_CONFIG_ERROR.to_owned()),
                "unexpected admission for value {invalid:?}"
            );
        }
        #[cfg(unix)]
        {
            let non_utf8 = OsStr::from_bytes(&[0xff]);
            assert_eq!(
                validate_ort_load_config_from_model(Some(non_utf8)),
                Err(UNSUPPORTED_ORT_LOAD_CONFIG_ERROR.to_owned())
            );
        }
    }

    #[test]
    fn ort_error_classifier_sanitizes_ort_load_config_from_model_failure_without_leaking_paths() {
        let raw_error = "/home/runner/work/ort-artifacts/ort-artifacts/onnxruntime/onnxruntime/core/session/inference_session.cc:478 void onnxruntime::InferenceSession::ConstructorCommon(const onnxruntime::SessionOptions&, const onnxruntime::Environment&) status.IsOK() was false. Could not finalize session options while constructing the inference session. Error Message: The only supported values for the environment variable ORT_LOAD_CONFIG_FROM_MODEL are '0' and '1'. The environment variable contained the value: null";

        for prefix in [
            PROJECTED_PREPARATION_ERROR_PREFIX,
            IN_MEMORY_PREPARATION_ERROR_PREFIX,
        ] {
            let formatted = format_ort_preparation_error(prefix, raw_error);
            assert_eq!(
                formatted,
                format!("{prefix}: invalid ORT_LOAD_CONFIG_FROM_MODEL environment setting")
            );
            assert!(!formatted.contains("/home/runner"));
            assert!(!formatted.contains("inference_session.cc"));
            assert!(!formatted.contains("null"));
        }
    }

    #[test]
    fn ort_error_classifier_maps_known_and_unknown_ort_failures_to_sanitized_categories() {
        let cases = [
            (
                "/home/runner/work/ort-artifacts/onnxruntime/core/session/inference_session.cc:478 Could not finalize session options while constructing the inference session. Error Message: Invalid intra_op_num_threads",
                "session options rejected",
            ),
            (
                "/home/runner/work/ort-artifacts/onnxruntime/core/session/onnxruntime_c_api.cc:123 AddExternalInitializers: external initializer 'embeddings.weight' has invalid type",
                "external initializer registration failed",
            ),
            (
                "/home/runner/work/ort-artifacts/onnxruntime/core/graph/model.cc:99 [ONNXRuntimeError] : 7 : INVALID_PROTOBUF : Load model from memory failed: Protobuf parsing failed",
                "invalid ONNX graph or protobuf",
            ),
            (
                "/home/runner/work/ort-artifacts/onnxruntime/core/session/inference_session.cc:500 void onnxruntime::InferenceSession::ConstructorCommon(const onnxruntime::SessionOptions&, const onnxruntime::Environment&) status.IsOK() was false. Out of memory",
                "ONNX Runtime session error",
            ),
        ];

        for (raw_error, expected_reason) in cases {
            let formatted =
                format_ort_preparation_error(PROJECTED_PREPARATION_ERROR_PREFIX, raw_error);
            assert_eq!(
                formatted,
                format!("{PROJECTED_PREPARATION_ERROR_PREFIX}: {expected_reason}")
            );
            assert!(!formatted.contains("/home/runner"));
            assert!(!formatted.contains(".cc:"));
            assert!(!formatted.contains("embeddings.weight"));
        }
    }

    fn preparation(
        provider: &str,
        model: &str,
        dimensions: usize,
        normalize: bool,
    ) -> heterarchy_alexandria_core::bulk_embedding::BulkEmbeddingPreparation {
        let item_id = match DocumentId::new("item-1".to_owned()) {
            Ok(value) => value,
            Err(error) => unreachable!("test item id must be valid: {error}"),
        };
        let document = match EmbeddingDocumentInput::new(
            item_id,
            "body".to_owned(),
            Some("Title".to_owned()),
            None,
        ) {
            Ok(value) => value,
            Err(error) => unreachable!("test document must be valid: {error}"),
        };
        let policy = match BulkEmbeddingPolicy::new(16) {
            Ok(value) => value,
            Err(error) => unreachable!("test policy must be valid: {error}"),
        };
        let request = match BulkEmbeddingRequest::new(
            EmbeddingModelContract {
                provider: provider.to_owned(),
                model: model.to_owned(),
                provider_version: "5.17.4".to_owned(),
                pooling_mode: "mean".to_owned(),
                normalize,
                dimensions,
                document_input_format: "metadata-v1+e5-passage-prefix-v1".to_owned(),
                input_kind:
                    heterarchy_alexandria_core::bulk_embedding::EmbeddingInputKind::E5Passage,
            },
            policy,
            vec![document],
        ) {
            Ok(value) => value,
            Err(error) => unreachable!("test request must be valid: {error}"),
        };
        match prepare_embedding_batch(request) {
            Ok(value) => value,
            Err(error) => unreachable!("test preparation must be valid: {error}"),
        }
    }

    fn multi_batch_preparation(
        item_count: usize,
        batch_size: usize,
    ) -> heterarchy_alexandria_core::bulk_embedding::BulkEmbeddingPreparation {
        let documents = (0..item_count)
            .map(|index| {
                let item_id = match DocumentId::new(format!("item-{index}")) {
                    Ok(value) => value,
                    Err(error) => unreachable!("test item id must be valid: {error}"),
                };
                match EmbeddingDocumentInput::new(
                    item_id,
                    format!("body-{index}"),
                    Some(format!("Title {index}")),
                    None,
                ) {
                    Ok(value) => value,
                    Err(error) => unreachable!("test document must be valid: {error}"),
                }
            })
            .collect::<Vec<_>>();
        let policy = match BulkEmbeddingPolicy::new(batch_size) {
            Ok(value) => value,
            Err(error) => unreachable!("test policy must be valid: {error}"),
        };
        let request = match BulkEmbeddingRequest::new(
            EmbeddingModelContract {
                provider: PROVIDER_NAME.to_owned(),
                model: MODEL_NAME.to_owned(),
                provider_version: "5.17.4".to_owned(),
                pooling_mode: "mean".to_owned(),
                normalize: true,
                dimensions: DIMENSIONS,
                document_input_format: "metadata-v1+e5-passage-prefix-v1".to_owned(),
                input_kind:
                    heterarchy_alexandria_core::bulk_embedding::EmbeddingInputKind::E5Passage,
            },
            policy,
            documents,
        ) {
            Ok(value) => value,
            Err(error) => unreachable!("test request must be valid: {error}"),
        };
        match prepare_embedding_batch(request) {
            Ok(value) => value,
            Err(error) => unreachable!("test preparation must be valid: {error}"),
        }
    }
}
