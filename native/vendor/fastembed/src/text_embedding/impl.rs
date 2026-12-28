//! Alexandria retains only the caller-supplied in-memory model path.

use crate::{
    Embedding, EmbeddingOutput, OutputKey, QuantizationMode, SingleBatchOutput,
    common::{init_session_builder, load_tokenizer},
    pooling::Pooling,
};
use anyhow::Result;
use ndarray::Array;
use ort::{
    session::Session,
    value::{TensorRef, Value},
};
use std::sync::Arc;
use tokenizers::Tokenizer;

use super::{
    DEFAULT_BATCH_SIZE, InitOptionsUserDefined, OwnedFloatTensorInitializer, PreparedTextEmbedding,
    TextEmbedding, UserDefinedEmbeddingModel, output,
};

impl TextEmbedding {
    /// Create a TextEmbedding instance from model files provided by the user.
    ///
    /// This can be used for 'bring your own' embedding models
    pub fn try_new_from_user_defined(
        model: UserDefinedEmbeddingModel,
        options: InitOptionsUserDefined,
    ) -> Result<Self> {
        let prepared = Self::prepare_user_defined(
            model.onnx_file,
            model.external_initializers,
            options,
            model.pooling,
            model.quantization,
            model.output_key,
            Vec::new(),
        )?;
        prepared.finish(model.tokenizer_files)
    }

    /// Prepare an in-memory ONNX model before transferring its tokenizer files.
    ///
    /// The returned value owns a usable ORT session but intentionally exposes no inference
    /// methods. Call `finish` only after the caller has validated all tokenizer assets.
    pub fn prepare_from_user_defined_onnx(
        onnx: impl AsRef<[u8]>,
        options: InitOptionsUserDefined,
        pooling: Option<Pooling>,
        quantization: QuantizationMode,
        output_key: Option<OutputKey>,
    ) -> Result<PreparedTextEmbedding> {
        Self::prepare_user_defined(
            onnx,
            Vec::new(),
            options,
            pooling,
            quantization,
            output_key,
            Vec::new(),
        )
    }

    /// Prepare an in-memory projected graph with owned named FLOAT tensors.
    pub fn prepare_from_projected_user_defined_onnx(
        onnx: impl AsRef<[u8]>,
        options: InitOptionsUserDefined,
        pooling: Option<Pooling>,
        quantization: QuantizationMode,
        output_key: Option<OutputKey>,
        initializers: Vec<OwnedFloatTensorInitializer>,
    ) -> Result<PreparedTextEmbedding> {
        Self::prepare_user_defined(
            onnx,
            Vec::new(),
            options,
            pooling,
            quantization,
            output_key,
            initializers,
        )
    }

    fn prepare_user_defined(
        onnx: impl AsRef<[u8]>,
        external_initializers: Vec<crate::text_embedding::ExternalInitializerFile>,
        options: InitOptionsUserDefined,
        pooling: Option<Pooling>,
        quantization: QuantizationMode,
        output_key: Option<OutputKey>,
        initializers: Vec<OwnedFloatTensorInitializer>,
    ) -> Result<PreparedTextEmbedding> {
        let InitOptionsUserDefined {
            execution_providers,
            max_length,
            intra_threads,
        } = options;
        let builder_error = |err: ort::Error<ort::session::builder::SessionBuilder>| {
            anyhow::Error::msg(err.to_string())
        };
        let mut session_builder = init_session_builder(execution_providers, intra_threads)?;

        for external_initializer_file in external_initializers {
            session_builder = session_builder
                .with_external_initializer_file_in_memory(
                    external_initializer_file.file_name,
                    external_initializer_file.buffer.into(),
                )
                .map_err(builder_error)?;
        }

        for initializer in initializers {
            session_builder = initializer
                .register(session_builder)
                .map_err(builder_error)?;
        }

        let session = session_builder.commit_from_memory(onnx.as_ref())?;
        // `onnx` is dropped on return, once ORT owns the committed session.
        Ok(PreparedTextEmbedding {
            session,
            max_length,
            pooling,
            quantization,
            output_key,
        })
    }

    /// Private method to return an instance
    fn new(
        tokenizer: Arc<Tokenizer>,
        session: Session,
        post_process: Option<Pooling>,
        quantization: QuantizationMode,
        output_key: Option<OutputKey>,
    ) -> Self {
        let need_token_type_ids = session
            .inputs()
            .iter()
            .any(|input| input.name() == "token_type_ids");

        Self {
            tokenizer,
            session,
            need_token_type_ids,
            pooling: post_process,
            quantization,
            output_key,
        }
    }
    /// Run bounded batches while retaining the configured output selection and pooling.
    pub fn transform<S: AsRef<str> + Send + Sync>(
        &mut self,
        texts: impl AsRef<[S]>,
        batch_size: Option<usize>,
    ) -> Result<EmbeddingOutput> {
        let texts = texts.as_ref();
        // Determine the batch size according to the quantization method used.
        // Default if not specified
        let batch_size = match self.quantization {
            QuantizationMode::Dynamic => {
                if let Some(batch_size) = batch_size {
                    if batch_size < texts.len() {
                        Err(anyhow::Error::msg(
                            "Dynamic quantization cannot be used with batching. \
                            This is due to the dynamic quantization process adjusting \
                            the data range to fit each batch, making the embeddings \
                            incompatible across batches. Try specifying a batch size \
                            of `None`, or use a model with static or no quantization.",
                        ))
                    } else {
                        Ok(texts.len())
                    }
                } else {
                    Ok(texts.len())
                }
            }
            _ => Ok(batch_size.unwrap_or(DEFAULT_BATCH_SIZE)),
        }?;
        anyhow::ensure!(batch_size > 0, "batch_size must be greater than 0");

        let batches = texts
            .chunks(batch_size)
            .map(|batch| {
                // Encode the texts in the batch
                let inputs = batch.iter().map(|text| text.as_ref()).collect();
                let encodings = self.tokenizer.encode_batch(inputs, true).map_err(|e| {
                    anyhow::Error::msg(e.to_string()).context("Failed to encode the batch.")
                })?;

                // Extract the encoding length and batch size
                let encoding_length = encodings
                    .first()
                    .ok_or_else(|| anyhow::anyhow!("Tokenizer returned empty encodings"))?
                    .len();
                let batch_size = batch.len();

                let shape = (batch_size, encoding_length);
                let max_size = encoding_length
                    .checked_mul(batch_size)
                    .ok_or_else(|| anyhow::anyhow!("Token batch size overflow"))?;
                let mut ids = Vec::with_capacity(max_size);
                let mut mask = Vec::with_capacity(max_size);
                let mut types = self
                    .need_token_type_ids
                    .then(|| Vec::with_capacity(max_size));
                for encoding in &encodings {
                    ids.extend(encoding.get_ids().iter().map(|&n| i64::from(n)));
                    mask.extend(encoding.get_attention_mask().iter().map(|&n| i64::from(n)));
                    if let Some(values) = &mut types {
                        values.extend(encoding.get_type_ids().iter().map(|&n| i64::from(n)));
                    }
                }
                let attention_mask_array = Array::from_shape_vec(shape, mask)?;
                let mut session_inputs = ort::inputs![
                    "input_ids" => Value::from_array(Array::from_shape_vec(shape, ids)?)?,
                    "attention_mask" => TensorRef::from_array_view(&attention_mask_array)?,
                ];
                if let Some(values) = types {
                    session_inputs.push((
                        "token_type_ids".into(),
                        Value::from_array(Array::from_shape_vec(shape, values)?)?.into(),
                    ));
                }

                let outputs_map = self
                    .session
                    .run(session_inputs)
                    .map_err(anyhow::Error::new)?
                    .into_iter()
                    .map(|(k, v)| (k.to_string(), v))
                    .collect();
                Ok(SingleBatchOutput {
                    outputs: outputs_map,
                    attention_mask_array,
                })
            })
            .collect::<Result<Vec<_>>>()?;

        Ok(EmbeddingOutput::new(batches))
    }

    /// Method to generate sentence embeddings for a collection of texts.
    ///
    /// Accepts anything that can be referenced as a slice of elements implementing
    /// [`AsRef<str>`], such as `Vec<String>`, `Vec<&str>`, `&[String]`, or `&[&str]`.
    ///
    /// The output is a [`Vec`] of [`Embedding`]s.
    ///
    /// # Note
    ///
    /// This method is a higher level method than [`TextEmbedding::transform`] by utilizing
    /// the default output precedence and array transformer for the [`TextEmbedding`] model.
    pub fn embed<S: AsRef<str> + Send + Sync>(
        &mut self,
        texts: impl AsRef<[S]>,
        batch_size: Option<usize>,
    ) -> Result<Vec<Embedding>> {
        let batches = self.transform(texts.as_ref(), batch_size)?;
        if let Some(output_key) = &self.output_key {
            batches.export_with_transformer(output::transformer_with_precedence(
                output_key,
                self.pooling.clone(),
            ))
        } else {
            batches.export_with_transformer(output::transformer_with_precedence(
                output::OUTPUT_TYPE_PRECEDENCE,
                self.pooling.clone(),
            ))
        }
    }
}

impl PreparedTextEmbedding {
    /// Load validated tokenizer assets and produce an inference-capable model.
    pub fn finish(self, tokenizer_files: crate::TokenizerFiles) -> Result<TextEmbedding> {
        let tokenizer = load_tokenizer(tokenizer_files, self.max_length)?;
        Ok(TextEmbedding::new(
            tokenizer,
            self.session,
            self.pooling,
            self.quantization,
            self.output_key,
        ))
    }
}
