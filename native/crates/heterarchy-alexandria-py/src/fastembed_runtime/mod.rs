//! Provider-owned `FastEmbed` inference for one initialized multilingual-E5 session.

mod embedding_artifact_builder;
mod session;

pub(crate) use embedding_artifact_builder::{
    MultilingualE5RuntimeBuilder, create_multilingual_e5_runtime_builder,
};
pub(crate) use session::MultilingualE5Session;
