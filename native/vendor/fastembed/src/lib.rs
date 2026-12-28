//! Alexandria's in-memory text-only FastEmbed subset. Python supplies verified assets.

mod common;
mod models;
pub mod output;
mod pooling;
mod text_embedding;

pub use crate::common::{Embedding, Error, TokenizerFiles};
pub use crate::models::quantization::QuantizationMode;
pub use crate::output::{EmbeddingOutput, OutputKey, OutputPrecedence, SingleBatchOutput};
pub use crate::pooling::Pooling;
pub use crate::text_embedding::{
    InitOptionsUserDefined, OwnedFloatTensorInitializer, PreparedTextEmbedding, TextEmbedding,
    UserDefinedEmbeddingModel,
};
pub use ort::execution_providers::ExecutionProviderDispatch;
