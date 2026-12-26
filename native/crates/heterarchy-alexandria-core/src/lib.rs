//! Pure Rust compute-domain scaffold for heterarchy-alexandria.
//!
//! Python remains authoritative for transport, persistence, lifecycle, and external effects.

pub mod bulk_embedding;
pub mod compile_plan;
pub mod context_reindex_manifest;
pub mod document_analysis;
pub mod graph_compute;
pub mod hash_fingerprint;
pub mod markdown_chunking;
pub mod onnx_initializer_projection;
pub mod onnx_model_policy;
pub mod reference_extraction;
pub mod retrieval_kernel;
mod text_compat;

/// Version of the request and response envelope shared by the JSON payloads.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct ComputeContractVersion(u16);

impl ComputeContractVersion {
    /// Current payload envelope version.
    pub const CURRENT: Self = Self(1);

    /// Return the numeric contract version for adapter diagnostics.
    #[must_use]
    pub const fn value(self) -> u16 {
        self.0
    }
}
