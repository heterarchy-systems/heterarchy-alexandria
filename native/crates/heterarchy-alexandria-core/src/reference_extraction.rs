//! Deterministic Obsidian reference extraction and edge-candidate planning.

mod markdown_mask;
#[cfg(test)]
mod tests;
mod types;

use std::collections::BTreeSet;
use std::sync::OnceLock;

use markdown_mask::{ExtractionPatterns, OriginalTextIndex, linkable_markdown};
use types::MAX_REFERENCES_PER_DOCUMENT;
pub use types::{
    EdgeCandidate, EdgeSourceKind, ExtractionWarning, ExtractionWarningCode, FrontmatterEdgeInput,
    FrontmatterTarget, REFERENCE_EXTRACTION_VERSION, ReferenceBatch, ReferenceBatchError,
    ReferenceBatchResult, ReferenceCandidate, ReferenceDocumentInput, ReferenceDocumentResult,
    ReferenceKind, ReferenceSourceRange, WarningLocation,
};

use crate::ComputeContractVersion;
use crate::hash_fingerprint::sha256_text;
use crate::text_compat::trim_python_whitespace;

static PATTERNS: OnceLock<Result<ExtractionPatterns, ReferenceBatchError>> = OnceLock::new();

/// Extract visible references and build normalized, deduplicated edge candidates.
///
/// # Errors
///
/// Returns an error only for invalid repository-owned regexes or internal source-map invariants.
pub fn extract_reference_batch(
    batch: ReferenceBatch,
) -> Result<ReferenceBatchResult, ReferenceBatchError> {
    let patterns = PATTERNS
        .get_or_init(ExtractionPatterns::compile)
        .as_ref()
        .map_err(Clone::clone)?;
    let mut results = Vec::with_capacity(batch.documents.len());
    for document in batch.documents {
        results.push(extract_document(document, patterns)?);
    }
    Ok(ReferenceBatchResult {
        contract_version: ComputeContractVersion::CURRENT.value(),
        extraction_version: REFERENCE_EXTRACTION_VERSION,
        results,
    })
}

fn extract_document(
    document: ReferenceDocumentInput,
    patterns: &ExtractionPatterns,
) -> Result<ReferenceDocumentResult, ReferenceBatchError> {
    let ReferenceDocumentInput {
        note_id,
        relative_path,
        alexandria_root,
        body,
        frontmatter_edges,
    } = document;
    let normalized_root = normalize_root(&alexandria_root);
    let mut state = EdgePlanState::new(note_id.as_str(), relative_path.as_str(), normalized_root);
    state.append_frontmatter(frontmatter_edges);
    let references = state.extract_body(&body, patterns)?;
    let EdgePlanState {
        edges, warnings, ..
    } = state;
    Ok(ReferenceDocumentResult {
        note_id,
        relative_path,
        references,
        edges,
        warnings,
    })
}

struct EdgePlanState<'source> {
    source_note_id: &'source str,
    source_path: &'source str,
    normalized_root: &'source str,
    seen: BTreeSet<(String, String, EdgeSourceKind, Option<String>)>,
    edges: Vec<EdgeCandidate>,
    warnings: Vec<ExtractionWarning>,
}

impl<'source> EdgePlanState<'source> {
    fn new(
        source_note_id: &'source str,
        source_path: &'source str,
        normalized_root: &'source str,
    ) -> Self {
        Self {
            source_note_id,
            source_path,
            normalized_root,
            seen: BTreeSet::new(),
            edges: Vec::new(),
            warnings: Vec::new(),
        }
    }

    fn append_frontmatter(&mut self, frontmatter_edges: Vec<FrontmatterEdgeInput>) {
        for frontmatter in frontmatter_edges {
            let (raw_target_path, target_note_id) = match frontmatter.target {
                FrontmatterTarget::Path(path) => (path, None),
                FrontmatterTarget::Both { path, note_id } => (path, Some(note_id)),
                FrontmatterTarget::NoteId(_) => {
                    self.warnings.push(ExtractionWarning {
                        code: ExtractionWarningCode::RejectedTarget,
                        message: "frontmatter target note id is missing a target path".to_owned(),
                        location: WarningLocation::FrontmatterField(frontmatter.source_field),
                    });
                    continue;
                }
            };
            let Some(target_path) = normalize_target_path(&raw_target_path, self.normalized_root)
            else {
                self.warnings.push(ExtractionWarning {
                    code: ExtractionWarningCode::RejectedTarget,
                    message: "frontmatter target is not a valid internal note path".to_owned(),
                    location: WarningLocation::FrontmatterField(frontmatter.source_field),
                });
                continue;
            };
            self.push_edge(EdgeCandidateInput {
                target_note_id,
                target_path,
                relation: frontmatter.relation,
                source_kind: EdgeSourceKind::Frontmatter,
                confidence: 1.0,
                reference_index: None,
            });
        }
    }

    fn extract_body(
        &mut self,
        body: &str,
        patterns: &ExtractionPatterns,
    ) -> Result<Vec<ReferenceCandidate>, ReferenceBatchError> {
        let linkable = linkable_markdown(body, patterns)?;
        let original_index = OriginalTextIndex::new(body);
        let mut references = Vec::new();
        for captures in patterns.wikilink.captures_iter(&linkable.text) {
            if references.len() >= MAX_REFERENCES_PER_DOCUMENT {
                return Err(ReferenceBatchError::new(format!(
                    "document {} exceeds the {MAX_REFERENCES_PER_DOCUMENT} reference limit",
                    self.source_note_id
                )));
            }
            let complete = captures
                .get(0)
                .ok_or_else(|| ReferenceBatchError::new("wikilink regex omitted complete match"))?;
            let target_capture = captures
                .get(1)
                .ok_or_else(|| ReferenceBatchError::new("wikilink regex omitted target capture"))?;
            let is_embed = complete.start() > 0
                && linkable.text.as_bytes().get(complete.start() - 1) == Some(&b'!');
            let visible_start = complete.start() - usize::from(is_embed);
            let source_range =
                linkable.source_range(visible_start, complete.end(), &original_index)?;
            let raw_wikilink = &linkable.text[complete.start()..complete.end()];
            let (heading, alias) = reference_fragments(raw_wikilink);
            let normalized_target_path =
                normalize_target_path(target_capture.as_str(), self.normalized_root);
            let reference_index = references.len();
            references.push(ReferenceCandidate {
                reference_index,
                kind: if is_embed {
                    ReferenceKind::Embed
                } else {
                    ReferenceKind::Wikilink
                },
                raw_syntax: linkable.text[visible_start..complete.end()].to_owned(),
                target_text: target_capture.as_str().to_owned(),
                heading,
                alias,
                normalized_target_path: normalized_target_path.clone(),
                source_range,
            });
            self.append_body_edge(normalized_target_path, source_range, reference_index);
        }
        Ok(references)
    }

    fn append_body_edge(
        &mut self,
        normalized_target_path: Option<String>,
        source_range: ReferenceSourceRange,
        reference_index: usize,
    ) {
        let Some(target_path) = normalized_target_path else {
            self.warnings.push(ExtractionWarning {
                code: ExtractionWarningCode::RejectedTarget,
                message: "wikilink target is not a valid internal note path".to_owned(),
                location: WarningLocation::BodySyntax(source_range),
            });
            return;
        };
        if target_path == self.source_path {
            return;
        }
        self.push_edge(EdgeCandidateInput {
            target_note_id: None,
            target_path,
            relation: "wikilink".to_owned(),
            source_kind: EdgeSourceKind::Wikilink,
            confidence: 0.5,
            reference_index: Some(reference_index),
        });
    }

    fn push_edge(&mut self, input: EdgeCandidateInput) {
        let key = (
            input.target_path.clone(),
            input.relation.clone(),
            input.source_kind,
            input.target_note_id.clone(),
        );
        if self.seen.insert(key) {
            self.edges
                .push(edge_candidate(self.source_note_id, self.source_path, input));
        }
    }
}

struct EdgeCandidateInput {
    target_note_id: Option<String>,
    target_path: String,
    relation: String,
    source_kind: EdgeSourceKind,
    confidence: f64,
    reference_index: Option<usize>,
}

fn edge_candidate(
    source_note_id: &str,
    source_path: &str,
    input: EdgeCandidateInput,
) -> EdgeCandidate {
    let source_kind_text = match input.source_kind {
        EdgeSourceKind::Frontmatter => "frontmatter",
        EdgeSourceKind::Wikilink => "wikilink",
    };
    let identity_material = [
        source_note_id,
        source_path,
        input.target_note_id.as_deref().unwrap_or(""),
        &input.target_path,
        &input.relation,
        source_kind_text,
    ]
    .join("|");
    let edge_id = sha256_text(&identity_material);
    EdgeCandidate {
        source_note_id: source_note_id.to_owned(),
        source_path: source_path.to_owned(),
        target_note_id: input.target_note_id,
        target_path: input.target_path,
        relation: input.relation,
        source_kind: input.source_kind,
        confidence: input.confidence,
        edge_id,
        identity_material,
        reference_index: input.reference_index,
    }
}

fn normalize_root(root: &str) -> &str {
    let normalized = trim_python_whitespace(root).trim_matches('/');
    if normalized.is_empty() {
        "."
    } else {
        normalized
    }
}

fn normalize_target_path(path: &str, root: &str) -> Option<String> {
    let mut normalized = trim_python_whitespace(path);
    if normalized.starts_with("[[") && normalized.ends_with("]]") {
        normalized = &normalized[2..normalized.len() - 2];
        normalized = normalized
            .split_once('|')
            .map_or(normalized, |parts| parts.0);
        normalized = normalized
            .split_once('#')
            .map_or(normalized, |parts| parts.0);
    }
    normalized = normalized.strip_prefix("./").unwrap_or(normalized);
    if normalized.is_empty()
        || normalized.contains("://")
        || normalized.starts_with('#')
        || normalized.to_ascii_lowercase().starts_with("artifact:")
        || normalized.to_ascii_lowercase().starts_with("evidence:")
    {
        return None;
    }
    let without_suffix = normalized.strip_suffix(".md").unwrap_or(normalized);
    let normalized_path = format!("{without_suffix}.md");
    if normalized_path.starts_with('/') || normalized_path.split('/').any(|segment| segment == "..")
    {
        return None;
    }
    if root == "." || normalized_path.starts_with(&format!("{root}/")) {
        Some(normalized_path)
    } else {
        Some(format!("{root}/{normalized_path}"))
    }
}

fn reference_fragments(raw_wikilink: &str) -> (Option<String>, Option<String>) {
    let inner = &raw_wikilink[2..raw_wikilink.len() - 2];
    let (target_and_heading, alias) = inner
        .split_once('|')
        .map_or((inner, None), |(target, alias)| {
            (target, Some(alias.to_owned()))
        });
    let heading = target_and_heading
        .split_once('#')
        .map(|(_, heading)| heading.to_owned());
    (heading, alias)
}
