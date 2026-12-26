//! Borrowed projection of large embedded FLOAT initializers into ORT-owned tensors.

mod rewrite;
#[cfg(test)]
mod tests;
mod wire;

use std::error::Error;
use std::fmt;

use rewrite::rewrite_model;
use wire::{GraphScan, scan_model, validate_float_length};

use crate::onnx_model_policy::EmbeddedOnnxModelError;

pub(super) const MODEL_GRAPH_FIELD: u64 = 7;
pub(super) const GRAPH_INITIALIZER_FIELD: u64 = 5;
pub(super) const TENSOR_DIMENSION_FIELD: u64 = 1;
pub(super) const TENSOR_DATA_TYPE_FIELD: u64 = 2;
pub(super) const TENSOR_SEGMENT_FIELD: u64 = 3;
pub(super) const TENSOR_NAME_FIELD: u64 = 8;
pub(super) const TENSOR_RAW_DATA_FIELD: u64 = 9;
pub(super) const TENSOR_EXTERNAL_DATA_FIELD: u64 = 13;
pub(super) const TENSOR_DATA_LOCATION_FIELD: u64 = 14;
pub(super) const ONNX_FLOAT_DATA_TYPE: u64 = 1;
pub(super) const ONNX_EXTERNAL_DATA_LOCATION: u64 = 1;
pub(super) const MIN_PROJECTED_TENSOR_BYTES: usize = 128;
pub(super) const PROJECTION_LOCATION_PREFIX: &str = "alexandria_owned_float_";

/// A stable, sanitized failure while deriving or validating a projection.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[non_exhaustive]
pub enum OnnxInitializerProjectionError {
    /// The original ONNX model did not pass the embedded-resource policy.
    InvalidModel(EmbeddedOnnxModelError),
    /// A malformed protobuf boundary was found while deriving the projection.
    InvalidProtobuf,
    /// A candidate FLOAT initializer had invalid dimensions or inconsistent bytes.
    InvalidInitializer,
    /// An initializer name could not be resolved or was duplicated.
    AmbiguousInitializerName,
    /// The registered value metadata did not exactly match projected tensors.
    RegistrationMismatch,
    /// Bounded projection metadata or protobuf output could not be allocated.
    ResourceExhausted,
}

impl OnnxInitializerProjectionError {
    /// Return a stable diagnostic code without including model data.
    #[must_use]
    pub const fn code(self) -> &'static str {
        match self {
            Self::InvalidModel(_) => "ONNX_INITIALIZER_PROJECTION_MODEL_REJECTED",
            Self::InvalidProtobuf => "ONNX_INITIALIZER_PROJECTION_INVALID_PROTOBUF",
            Self::InvalidInitializer => "ONNX_INITIALIZER_PROJECTION_INVALID_TENSOR",
            Self::AmbiguousInitializerName => "ONNX_INITIALIZER_PROJECTION_NAME_AMBIGUOUS",
            Self::RegistrationMismatch => "ONNX_INITIALIZER_PROJECTION_REGISTRATION_MISMATCH",
            Self::ResourceExhausted => "ONNX_INITIALIZER_PROJECTION_RESOURCE_EXHAUSTED",
        }
    }
}

impl fmt::Display for OnnxInitializerProjectionError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.code())
    }
}

impl Error for OnnxInitializerProjectionError {}

/// One borrowed FLOAT tensor selected by a validated model projection.
#[derive(Debug, Clone)]
pub struct ProjectedFloatInitializer<'a> {
    name: &'a str,
    dimensions: Vec<i64>,
    raw_data: &'a [u8],
}

impl<'a> ProjectedFloatInitializer<'a> {
    /// Return the effective ONNX tensor name after protobuf singular-field merging.
    #[must_use]
    pub const fn name(&self) -> &'a str {
        self.name
    }

    /// Return the ordered ONNX dimensions, including an empty scalar shape.
    #[must_use]
    pub fn dimensions(&self) -> &[i64] {
        &self.dimensions
    }

    /// Return the exact borrowed little-endian FLOAT payload bytes.
    #[must_use]
    pub const fn raw_data(&self) -> &'a [u8] {
        self.raw_data
    }
}

/// Owned slim protobuf paired with its borrowed projected tensor payloads.
#[derive(Debug)]
pub struct ModelProjection<'a> {
    model_bytes: Vec<u8>,
    initializers: Vec<ProjectedFloatInitializer<'a>>,
}

impl<'a> ModelProjection<'a> {
    /// Return every borrowed initializer represented by the owned protobuf.
    #[must_use]
    pub fn initializers(&self) -> &[ProjectedFloatInitializer<'a>] {
        &self.initializers
    }

    /// Verify registered SDK-owned tensor metadata matches projected initializers in order.
    ///
    /// # Errors
    ///
    /// Returns [`OnnxInitializerProjectionError::RegistrationMismatch`] on any mismatch.
    pub fn validate_registrations<'r, I>(
        &self,
        registrations: I,
    ) -> Result<(), OnnxInitializerProjectionError>
    where
        I: IntoIterator<Item = InitializerRegistration<'r>>,
    {
        let mut actual = registrations.into_iter();
        for expected in &self.initializers {
            let registered = actual
                .next()
                .ok_or(OnnxInitializerProjectionError::RegistrationMismatch)?;
            if registered.name != expected.name
                || registered.dimensions != expected.dimensions.as_slice()
                || registered.data_type != 1_i32
            {
                return Err(OnnxInitializerProjectionError::RegistrationMismatch);
            }
        }
        if actual.next().is_some() {
            return Err(OnnxInitializerProjectionError::RegistrationMismatch);
        }
        Ok(())
    }

    /// Consume the projection, releasing borrowed tensor descriptions with it.
    #[must_use]
    pub fn into_model_bytes(self) -> Vec<u8> {
        self.model_bytes
    }
}

/// Immutable metadata read from an SDK-owned tensor registration.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct InitializerRegistration<'a> {
    /// Exact effective ONNX tensor name.
    pub name: &'a str,
    /// Ordered dimensions reported by the registered tensor.
    pub dimensions: &'a [i64],
    /// ONNX element type identifier (FLOAT is 1).
    pub data_type: i32,
}

/// Validate the embedded-ONNX policy and project large dense FLOAT initializers.
///
/// Returns `Ok(None)` when no initializer qualifies so callers may load `input` directly.
///
/// # Errors
///
/// Returns policy, protobuf, candidate metadata, duplicate/unresolved name, or OOM errors.
pub fn project_embedded_float_initializers(
    input: &[u8],
) -> Result<Option<ModelProjection<'_>>, OnnxInitializerProjectionError> {
    let (model_fields, mut graphs) = scan_model(input)?;
    let Some(initializers) = select_initializers(&mut graphs)? else {
        return Ok(None);
    };
    let model_bytes = rewrite_model(&model_fields, &graphs)?;
    Ok(Some(ModelProjection {
        model_bytes,
        initializers,
    }))
}

fn select_initializers<'a>(
    graphs: &mut [GraphScan<'a>],
) -> Result<Option<Vec<ProjectedFloatInitializer<'a>>>, OnnxInitializerProjectionError> {
    let mut has_unresolved_name = false;
    let initializer_count = graphs
        .iter()
        .try_fold(0_usize, |total, graph| {
            total.checked_add(graph.tensors.len())
        })
        .ok_or(OnnxInitializerProjectionError::ResourceExhausted)?;
    let mut names = Vec::new();
    names
        .try_reserve_exact(initializer_count)
        .map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?;
    let mut has_candidate = false;
    for graph in graphs.iter() {
        for tensor in &graph.tensors {
            if tensor.name.has_invalid_utf8 {
                has_unresolved_name = true;
            }
            if let Some(name) = tensor.name.effective {
                names.push(name);
            }
            has_candidate |= tensor.is_candidate();
        }
    }
    if !has_candidate {
        return Ok(None);
    }
    names.sort_unstable();
    let has_duplicate_name = names.windows(2).any(|pair| pair[0] == pair[1]);
    if has_unresolved_name || has_duplicate_name {
        return Err(OnnxInitializerProjectionError::AmbiguousInitializerName);
    }

    let mut initializers = Vec::new();
    for graph in graphs.iter_mut() {
        for tensor in &mut graph.tensors {
            if !tensor.is_candidate() {
                continue;
            }
            if !tensor.dimensions.valid {
                return Err(OnnxInitializerProjectionError::InvalidInitializer);
            }
            let name = tensor
                .name
                .effective
                .filter(|name| !name.is_empty() && !name.contains('\0'))
                .ok_or(OnnxInitializerProjectionError::AmbiguousInitializerName)?;
            let raw_data = tensor
                .raw_data
                .ok_or(OnnxInitializerProjectionError::InvalidInitializer)?;
            validate_float_length(&tensor.dimensions.values, raw_data.len())?;

            initializers
                .try_reserve(1)
                .map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?;
            tensor.selected_index = Some(initializers.len());
            let mut owned_dimensions = Vec::new();
            owned_dimensions
                .try_reserve_exact(tensor.dimensions.values.len())
                .map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?;
            owned_dimensions.extend_from_slice(&tensor.dimensions.values);
            initializers.push(ProjectedFloatInitializer {
                name,
                dimensions: owned_dimensions,
                raw_data,
            });
        }
    }

    if initializers.is_empty() {
        return Ok(None);
    }

    Ok(Some(initializers))
}
