//! Synchronized streamed transfer of the fixed multilingual-E5 model assets.

use std::sync::{Mutex, MutexGuard};

use heterarchy_alexandria_model_buffer::MutableModelBuffer;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

use super::session::{MultilingualE5Session, initialize_session, prepare_session};

const ASSET_NAMES: [&str; 5] = [
    "onnx/model.onnx",
    "tokenizer.json",
    "config.json",
    "special_tokens_map.json",
    "tokenizer_config.json",
];
const MAX_EMBEDDING_THREADS: usize = 4_096;

/// Create the one-shot native builder for a fixed multilingual-E5 runtime.
///
/// # Errors
///
/// Returns a sanitized configuration error when the requested thread count is unsupported.
pub(crate) fn create_multilingual_e5_runtime_builder(
    threads: usize,
) -> Result<MultilingualE5RuntimeBuilder, String> {
    validate_threads(threads)?;
    Ok(MultilingualE5RuntimeBuilder {
        state: Mutex::new(Some(BuilderPhase::new(threads))),
    })
}

/// One-shot receiver for the five fixed multilingual-E5 model assets.
#[pyclass(frozen, module = "heterarchy_alexandria_native")]
pub(crate) struct MultilingualE5RuntimeBuilder {
    state: Mutex<Option<BuilderPhase>>,
}

#[pymethods]
impl MultilingualE5RuntimeBuilder {
    /// Begin the next fixed-name model asset with its declared byte length.
    fn begin_asset(&self, python: Python<'_>, name: &str, size: usize) -> PyResult<()> {
        python
            .detach(|| apply_transfer_operation(&self.state, |phase| phase.begin_asset(name, size)))
            .map_err(PyValueError::new_err)
    }

    /// Append one immutable chunk to the currently open model asset.
    fn write_chunk(&self, python: Python<'_>, chunk: &[u8]) -> PyResult<()> {
        python
            .detach(|| apply_transfer_operation(&self.state, |phase| phase.write_chunk(chunk)))
            .map_err(PyValueError::new_err)
    }

    /// Mark one asset complete only after the Python reader validated its digest and fences.
    fn asset_verified(&self, python: Python<'_>, name: &str) -> PyResult<()> {
        python
            .detach(|| apply_transfer_operation(&self.state, |phase| phase.asset_verified(name)))
            .map_err(PyValueError::new_err)
    }

    /// Consume the completed transfer and initialize its provider-owned native session.
    fn finish(&self, python: Python<'_>) -> PyResult<Py<MultilingualE5Session>> {
        let session = python
            .detach(|| take_builder_state(&self.state).and_then(finish_state))
            .map_err(PyValueError::new_err)?;
        Py::new(python, session)
    }

    /// Drop pending native buffers without allowing cleanup to mask an active Python error.
    fn close(&self, python: Python<'_>) {
        python.detach(|| close_builder_state(&self.state));
    }
}

enum BuilderPhase {
    AwaitingOnnx {
        threads: usize,
    },
    ReceivingOnnx {
        threads: usize,
        onnx: MutableModelBuffer,
        written: usize,
        declared_length: usize,
    },
    VerifyingOnnx {
        threads: usize,
        onnx: MutableModelBuffer,
    },
    AwaitingTokenizer {
        prepared: fastembed::PreparedTextEmbedding,
        assets: [Vec<u8>; 4],
        next_index: usize,
    },
    ReceivingTokenizer {
        prepared: fastembed::PreparedTextEmbedding,
        assets: [Vec<u8>; 4],
        next_index: usize,
        written: usize,
        declared_length: usize,
    },
    VerifyingTokenizer {
        prepared: fastembed::PreparedTextEmbedding,
        assets: [Vec<u8>; 4],
        next_index: usize,
    },
    Ready(CompletedAssets),
}

impl BuilderPhase {
    const fn new(threads: usize) -> Self {
        Self::AwaitingOnnx { threads }
    }

    fn begin_asset(self, name: &str, declared_length: usize) -> Result<Self, String> {
        match self {
            Self::AwaitingOnnx { threads } => {
                if name != ASSET_NAMES[0] {
                    return Err(transfer_error("asset name or order is invalid"));
                }
                let onnx = MutableModelBuffer::new(declared_length)
                    .map_err(|_| transfer_error("cannot allocate the ONNX model buffer"))?;
                if declared_length == 0 {
                    Ok(Self::VerifyingOnnx { threads, onnx })
                } else {
                    Ok(Self::ReceivingOnnx {
                        threads,
                        onnx,
                        written: 0,
                        declared_length,
                    })
                }
            }
            Self::AwaitingTokenizer {
                prepared,
                mut assets,
                next_index,
            } => {
                let Some(expected_name) = ASSET_NAMES.get(next_index) else {
                    return Err(transfer_error("all model assets are already verified"));
                };
                if name != *expected_name {
                    return Err(transfer_error("asset name or order is invalid"));
                }
                let Some(asset) = assets.get_mut(next_index - 1) else {
                    return Err(transfer_error("asset transfer state is invalid"));
                };
                asset
                    .try_reserve_exact(declared_length)
                    .map_err(|_| transfer_error("cannot reserve declared asset length"))?;
                if declared_length == 0 {
                    Ok(Self::VerifyingTokenizer {
                        prepared,
                        assets,
                        next_index,
                    })
                } else {
                    Ok(Self::ReceivingTokenizer {
                        prepared,
                        assets,
                        next_index,
                        written: 0,
                        declared_length,
                    })
                }
            }
            Self::Ready(_) => Err(transfer_error("all model assets are already verified")),
            Self::ReceivingOnnx { .. }
            | Self::VerifyingOnnx { .. }
            | Self::ReceivingTokenizer { .. }
            | Self::VerifyingTokenizer { .. } => {
                Err(transfer_error("previous asset is incomplete"))
            }
        }
    }

    fn write_chunk(self, chunk: &[u8]) -> Result<Self, String> {
        match self {
            Self::ReceivingOnnx {
                threads,
                mut onnx,
                written,
                declared_length,
            } => {
                let new_length = checked_chunk_length(written, chunk.len(), declared_length)?;
                onnx.as_mut()[written..new_length].copy_from_slice(chunk);
                if new_length == declared_length {
                    Ok(Self::VerifyingOnnx { threads, onnx })
                } else {
                    Ok(Self::ReceivingOnnx {
                        threads,
                        onnx,
                        written: new_length,
                        declared_length,
                    })
                }
            }
            Self::ReceivingTokenizer {
                prepared,
                mut assets,
                next_index,
                written,
                declared_length,
            } => {
                let new_length = checked_chunk_length(written, chunk.len(), declared_length)?;
                let Some(asset) = assets.get_mut(next_index - 1) else {
                    return Err(transfer_error("asset transfer state is invalid"));
                };
                asset.extend_from_slice(chunk);
                if new_length == declared_length {
                    Ok(Self::VerifyingTokenizer {
                        prepared,
                        assets,
                        next_index,
                    })
                } else {
                    Ok(Self::ReceivingTokenizer {
                        prepared,
                        assets,
                        next_index,
                        written: new_length,
                        declared_length,
                    })
                }
            }
            _ => Err(transfer_error("no asset is open for writing")),
        }
    }

    fn asset_verified(self, name: &str) -> Result<Self, String> {
        match self {
            Self::VerifyingOnnx { threads, onnx } => {
                validate_asset_verification(0, name)?;
                let onnx = onnx
                    .freeze()
                    .map_err(|_| transfer_error("cannot seal the ONNX model buffer"))?;
                let prepared = prepare_session(onnx, threads)?;
                Ok(Self::AwaitingTokenizer {
                    prepared,
                    assets: std::array::from_fn(|_| Vec::new()),
                    next_index: 1,
                })
            }
            Self::VerifyingTokenizer {
                prepared,
                assets,
                next_index,
            } => {
                validate_asset_verification(next_index, name)?;
                let next = next_index + 1;
                if next == ASSET_NAMES.len() {
                    let [tokenizer, config, special_tokens_map, tokenizer_config] = assets;
                    Ok(Self::Ready(CompletedAssets {
                        prepared,
                        tokenizer,
                        config,
                        special_tokens_map,
                        tokenizer_config,
                    }))
                } else {
                    Ok(Self::AwaitingTokenizer {
                        prepared,
                        assets,
                        next_index: next,
                    })
                }
            }
            Self::Ready(_) => Err(transfer_error("all model assets are already verified")),
            _ => Err(transfer_error("asset has not completed transfer")),
        }
    }

    fn into_complete_assets(self) -> Result<CompletedAssets, String> {
        match self {
            Self::Ready(assets) => Ok(assets),
            _ => Err(transfer_error(
                "all five model assets must be verified before finish",
            )),
        }
    }
}

struct CompletedAssets {
    prepared: fastembed::PreparedTextEmbedding,
    tokenizer: Vec<u8>,
    config: Vec<u8>,
    special_tokens_map: Vec<u8>,
    tokenizer_config: Vec<u8>,
}

fn validate_asset_verification(next_asset_index: usize, name: &str) -> Result<(), String> {
    let Some(expected_name) = ASSET_NAMES.get(next_asset_index) else {
        return Err(transfer_error("all model assets are already verified"));
    };
    if name != *expected_name {
        return Err(transfer_error("asset verification order is invalid"));
    }
    Ok(())
}

fn validate_threads(threads: usize) -> Result<(), String> {
    if threads == 0 || threads > MAX_EMBEDDING_THREADS {
        return Err(format!(
            "NATIVE_EMBEDDING_RUNTIME_ERROR: threads must be between 1 and {MAX_EMBEDDING_THREADS}"
        ));
    }
    Ok(())
}

fn checked_chunk_length(current: usize, chunk: usize, expected: usize) -> Result<usize, String> {
    let new_length = current
        .checked_add(chunk)
        .ok_or_else(|| transfer_error("asset byte count overflow"))?;
    if new_length > expected {
        return Err(transfer_error("asset chunk exceeds declared length"));
    }
    Ok(new_length)
}

/// Lock the builder, dropping its buffers when an earlier transition panicked.
fn lock_builder_state(
    state: &Mutex<Option<BuilderPhase>>,
) -> Result<MutexGuard<'_, Option<BuilderPhase>>, String> {
    state.lock().map_err(|poisoned| {
        drop(poisoned.into_inner().take());
        transfer_error("builder state lock was poisoned")
    })
}

fn apply_transfer_operation(
    state: &Mutex<Option<BuilderPhase>>,
    operation: impl FnOnce(BuilderPhase) -> Result<BuilderPhase, String>,
) -> Result<(), String> {
    let mut guard = lock_builder_state(state)?;
    let Some(phase) = guard.take() else {
        return Err(transfer_error("builder has already been consumed"));
    };
    match operation(phase) {
        Ok(next) => {
            *guard = Some(next);
            Ok(())
        }
        Err(error) => {
            drop(guard);
            Err(error)
        }
    }
}

fn take_builder_state(state: &Mutex<Option<BuilderPhase>>) -> Result<BuilderPhase, String> {
    let mut guard = lock_builder_state(state)?;
    guard
        .take()
        .ok_or_else(|| transfer_error("builder has already been consumed"))
}

fn close_builder_state(state: &Mutex<Option<BuilderPhase>>) {
    let pending = match state.lock() {
        Ok(mut guard) => guard.take(),
        Err(poisoned) => poisoned.into_inner().take(),
    };
    drop(pending);
}

fn finish_state(state: BuilderPhase) -> Result<MultilingualE5Session, String> {
    let assets = state.into_complete_assets()?;
    initialize_session(
        assets.prepared,
        assets.tokenizer,
        assets.config,
        assets.special_tokens_map,
        assets.tokenizer_config,
    )
}

fn transfer_error(message: &str) -> String {
    format!("NATIVE_EMBEDDING_RUNTIME_TRANSFER_ERROR: {message}")
}

#[cfg(test)]
mod tests {
    use super::{
        ASSET_NAMES, BuilderPhase, apply_transfer_operation, close_builder_state,
        validate_asset_verification,
    };
    use std::sync::Mutex;

    fn is_closed(state: &Mutex<Option<BuilderPhase>>) -> bool {
        match state.lock() {
            Ok(guard) => guard.is_none(),
            Err(poisoned) => poisoned.into_inner().is_none(),
        }
    }

    fn onnx_phase_with_bytes(bytes: &[u8]) -> BuilderPhase {
        let phase = BuilderPhase::new(4);
        let phase = match phase.begin_asset(ASSET_NAMES[0], bytes.len()) {
            Ok(next) => next,
            Err(error) => unreachable!("fixed small ONNX fixture must begin: {error}"),
        };
        match phase.write_chunk(bytes) {
            Ok(next) => next,
            Err(error) => unreachable!("fixed ONNX fixture chunk must be accepted: {error}"),
        }
    }

    #[test]
    fn asset_verification_rejects_wrong_and_repeated_markers() {
        assert!(validate_asset_verification(0, ASSET_NAMES[1]).is_err());
        assert!(validate_asset_verification(ASSET_NAMES.len(), "extra").is_err());
        assert!(validate_asset_verification(2, ASSET_NAMES[2]).is_ok());
        assert!(validate_asset_verification(3, ASSET_NAMES[2]).is_err());
    }

    #[test]
    fn premature_asset_verification_consumes_builder_and_pending_buffers() {
        let phase = match BuilderPhase::new(4).begin_asset(ASSET_NAMES[0], 9) {
            Ok(next) => next,
            Err(error) => unreachable!("ONNX begin must succeed: {error}"),
        };
        let phase = match phase.write_chunk(b"onnx") {
            Ok(next) => next,
            Err(error) => unreachable!("partial write must succeed: {error}"),
        };
        let shared_state = Mutex::new(Some(phase));
        let result =
            apply_transfer_operation(&shared_state, |state| state.asset_verified(ASSET_NAMES[0]));

        assert!(result.is_err());
        assert!(is_closed(&shared_state));
    }

    #[test]
    fn repeated_asset_verification_consumes_builder() {
        let shared_state = Mutex::new(Some(onnx_phase_with_bytes(b"not-an-onnx")));
        let first =
            apply_transfer_operation(&shared_state, |state| state.asset_verified(ASSET_NAMES[0]));
        assert!(first.is_err());
        assert!(is_closed(&shared_state));

        let repeated =
            apply_transfer_operation(&shared_state, |state| state.asset_verified(ASSET_NAMES[0]));
        assert!(repeated.is_err());
        assert!(is_closed(&shared_state));
    }

    #[test]
    fn invalid_onnx_is_rejected_at_its_verified_boundary_and_consumes_builder() {
        let shared_state = Mutex::new(Some(BuilderPhase::new(4)));
        assert!(
            apply_transfer_operation(&shared_state, |state| {
                state.begin_asset(ASSET_NAMES[0], b"not-an-onnx".len())
            })
            .is_ok()
        );
        assert!(
            apply_transfer_operation(&shared_state, |state| { state.write_chunk(b"not-an-onnx") })
                .is_ok()
        );

        let result =
            apply_transfer_operation(&shared_state, |state| state.asset_verified(ASSET_NAMES[0]));
        assert!(result.is_err());
        assert!(is_closed(&shared_state));
    }

    #[test]
    fn wrong_asset_order_consumes_and_drops_builder() {
        let shared_state = Mutex::new(Some(BuilderPhase::new(4)));
        let result = apply_transfer_operation(&shared_state, |state| {
            state.begin_asset("tokenizer.json", 2)
        });

        assert!(result.is_err());
        assert!(is_closed(&shared_state));
    }

    #[test]
    fn overlong_chunk_consumes_and_drops_builder() {
        let phase = match BuilderPhase::new(4).begin_asset(ASSET_NAMES[0], 2) {
            Ok(next) => next,
            Err(error) => unreachable!("ONNX begin must succeed: {error}"),
        };
        let phase = match phase.write_chunk(b"o") {
            Ok(next) => next,
            Err(error) => unreachable!("partial write must succeed: {error}"),
        };
        let shared_state = Mutex::new(Some(phase));
        let result = apply_transfer_operation(&shared_state, |state| state.write_chunk(b"extra"));

        assert!(result.is_err());
        assert!(is_closed(&shared_state));
    }

    #[test]
    fn chunk_lengths_reject_overrun_and_arithmetic_overflow() {
        assert_eq!(super::checked_chunk_length(2, 1, 3), Ok(3));
        assert!(super::checked_chunk_length(2, 2, 3).is_err());
        assert!(super::checked_chunk_length(usize::MAX, 1, usize::MAX).is_err());
    }

    #[test]
    fn unallocatable_onnx_length_consumes_builder() {
        let shared_state = Mutex::new(Some(BuilderPhase::new(4)));
        let result = apply_transfer_operation(&shared_state, |state| {
            state.begin_asset(ASSET_NAMES[0], usize::MAX)
        });

        assert!(result.is_err());
        assert!(is_closed(&shared_state));
    }

    #[test]
    fn close_is_idempotent_and_drops_pending_assets() {
        let phase = match BuilderPhase::new(4).begin_asset(ASSET_NAMES[0], 4) {
            Ok(next) => next,
            Err(error) => unreachable!("first fixed asset must begin: {error}"),
        };
        let phase = match phase.write_chunk(b"ab") {
            Ok(next) => next,
            Err(error) => unreachable!("partial initial ONNX chunk must be accepted: {error}"),
        };
        let shared_state = Mutex::new(Some(phase));

        close_builder_state(&shared_state);
        close_builder_state(&shared_state);

        assert!(is_closed(&shared_state));
    }
}
