#![cfg_attr(docsrs, feature(doc_cfg))]
//! [FastEmbed](https://github.com/Anush008/fastembed-rs) - Fast, light, accurate library built for retrieval embedding generation.
//!
//! Local ONNX inference, synchronous, no Tokio. Models download once and run offline thereafter.
//!
//! # What's here
//!
//! - [`TextEmbedding`] - dense text embeddings (default: BGE small en v1.5)
//!
//! # Model cache
//!
//! Models download to `./.fastembed_cache` on first use, then load from there.
//! Override the location with the `FASTEMBED_CACHE_DIR` env var or
//! [`TextInitOptions`]`::with_cache_dir`. `HF_HOME` takes precedence over both;
//! set `HF_ENDPOINT` to pull from a mirror.
//!
#![cfg_attr(
    feature = "hf-hub",
    doc = r#"
 ### Instantiating [TextEmbedding](crate::TextEmbedding)
 ```
 use fastembed::{TextEmbedding, TextInitOptions, EmbeddingModel};

# fn model_demo() -> anyhow::Result<()> {
 // With default TextInitOptions
 let model = TextEmbedding::try_new(Default::default())?;

 // List all supported models
 dbg!(TextEmbedding::list_supported_models());

 // With custom TextInitOptions
 let model = TextEmbedding::try_new(
        TextInitOptions::new(EmbeddingModel::AllMiniLML6V2).with_show_download_progress(true),
 )?;
 # Ok(())
 # }
 ```
"#
)]
//! Find more info about the available options in the [TextInitOptions](crate::TextInitOptions) documentation.
//!
#![cfg_attr(
    feature = "hf-hub",
    doc = r#"
 ### Embeddings generation
```
# use fastembed::{TextEmbedding, TextInitOptions, EmbeddingModel};
# fn embedding_demo() -> anyhow::Result<()> {
# let mut model: TextEmbedding = TextEmbedding::try_new(Default::default())?;
 let documents = vec![
    "passage: Hello, World!",
    "query: Hello, World!",
    "passage: This is an example passage.",
    // You can leave out the prefix but it's recommended
    "fastembed-rs is licensed under Apache 2.0"
    ];

 // Generate embeddings with the default batch size, 256
 let embeddings = model.embed(documents, None)?;

 println!("Embeddings length: {}", embeddings.len()); // -> Embeddings length: 4
 # Ok(())
 # }
 ```
"#
)]

mod common;
mod init;
mod models;
pub mod output;
mod pooling;
pub mod similarity;
mod text_embedding;

pub use ort::execution_providers::ExecutionProviderDispatch;

pub use crate::common::{Embedding, Error, TokenizerFiles, get_cache_dir};
pub use crate::models::{model_info::ModelInfo, quantization::QuantizationMode};
pub use crate::output::{EmbeddingOutput, OutputKey, OutputPrecedence, SingleBatchOutput};
pub use crate::pooling::Pooling;

// For all Embedding
pub use crate::init::{InitOptions as BaseInitOptions, InitOptionsWithLength};
pub use crate::models::ModelTrait;

// For Text Embedding
pub use crate::models::text_embedding::EmbeddingModel;
#[deprecated(note = "use `TextInitOptions` instead")]
pub use crate::text_embedding::TextInitOptions as InitOptions;
pub use crate::text_embedding::{
    InitOptionsUserDefined, OwnedFloatTensorInitializer, PreparedTextEmbedding, TextEmbedding,
    TextInitOptions, UserDefinedEmbeddingModel,
};
