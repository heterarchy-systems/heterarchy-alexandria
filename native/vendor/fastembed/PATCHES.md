# FastEmbed 5.17.4 local patch

`UPSTREAM.json` records the archive checksum, upstream revision and hashes of
the retained files. The license is in `LICENSE`. This text-only subset is
selected by `[patch.crates-io]` and uses the workspace lockfile.

- `Cargo.toml`, `src/init.rs`, `src/lib.rs` and `src/models/` restrict the
  dependency and model surface to the retained text implementation.
- `src/common.rs` configures padding and truncation on the owned tokenizer.
- `src/text_embedding/` separates ONNX preparation from tokenizer loading.
  The serialized model can be released before the tokenizer is decoded.
  Inference is exposed only after the staged constructor consumes
  `finish(tokenizer_files)`. The file-buffer constructor is unchanged.

## Initializer lifetime

Alexandria validates the embedded model, projects selected FLOAT tensors and
checks the names, dimensions and types against their registrations. The
projected graph uses internal placeholder locations. `with_external_initializer`
resolves these during graph loading. `with_initializer` lets the CPU session
use the same checked tensor for inference. Both registrations retain an
`Arc` to one backing allocation. The pinned ORT binding keeps the handles
alive for the session. Graph loading can still allocate temporary copies.

Registration failures propagate. The original model policy, data sources,
weights, tokenizer, pooling, normalization and execution options are unchanged.
No external model files or network lookups are introduced.

## Verification

Compare the files listed in `patches` against their original archive members.
The `files` map contains the deployed file hashes. The three
`owned_initializer_` tests exercise shape validation, tensor contents and
the two ORT registrations. Before updating the dependency, also compare real
query and document vectors, repeated latency, peak and resident memory on
the same model and host. Remove the local lifetime patch when upstream
provides equivalent behavior.
