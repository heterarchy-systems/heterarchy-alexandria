# FastEmbed 5.17.4 local patch

`UPSTREAM.json` records the archive checksum, upstream revision and hashes of
the retained files. The license is in `LICENSE`. This text-only subset is
selected by `[patch.crates-io]` and uses the workspace lockfile.

The local crate is private. Alexandria uses the staged, in-memory text
constructors. Python verifies and transfers the model and tokenizer files.
The upstream README and original manifest describe the full upstream crate.
This subset omits the model catalogue, downloader, cache path selection,
similarity helpers and their unused dependencies. The serialized ONNX buffer
can be released before the tokenizer is decoded.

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

The largest live CPU table is eligible for reuse on little-endian hosts
after checking dimensions and every byte. The table retains each caller's
registration name. The tokenizer key covers the requested length and all
four length-prefixed files using SHA-256 from the existing lockfile.
Each lookup holds one weak reference. Only successful initialization
publishes an object, and the final session can free it. Lookup locks are
used during initialization. Sessions own separate thread pools and
inference gates. Masked mean pooling accumulates token rows directly.

## Verification

Check the upstream archive digest, every retained file and the original and
patched hashes in `UPSTREAM.json`. The repository test gate runs this
subset's library tests, including weak ownership, shape checks, tokenizer
configuration changes and masked padding. Also compare real vectors, warm
latency and resident memory across two independent sessions before changing
the dependency. Remove the local patch when upstream provides equivalent
behavior.
