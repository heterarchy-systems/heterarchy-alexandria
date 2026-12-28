//! Deterministic Markdown document and frontmatter analysis.

use std::collections::BTreeSet;
use std::error::Error;
use std::fmt::{Display, Formatter};

use serde::Serialize;

use crate::ComputeContractVersion;

/// Version of the document-analysis result schema.
pub const DOCUMENT_ANALYSIS_VERSION: u16 = 1;

const MAX_DOCUMENTS_PER_BATCH: usize = 4_096;
const MAX_DOCUMENT_BYTES: usize = 16 * 1024 * 1024;
const MAX_BATCH_BYTES: usize = 128 * 1024 * 1024;

/// Stable caller-owned identity for one document in a native batch.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize)]
#[serde(transparent)]
pub struct DocumentId(String);

impl DocumentId {
    /// Create a non-empty document identity.
    ///
    /// # Errors
    ///
    /// Returns an error when the identity is blank or contains a null byte.
    pub fn new(value: String) -> Result<Self, BatchValidationError> {
        validate_identity("document_id", &value)?;
        Ok(Self(value))
    }

    /// Return the caller-provided identity.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }

    pub(crate) fn into_string(self) -> String {
        self.0
    }
}

/// Caller-selected vault-relative path used only for result correlation.
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize)]
#[serde(transparent)]
pub struct RelativeVaultPath(String);

impl RelativeVaultPath {
    /// Create a non-empty path identity without taking path-policy authority from Python.
    ///
    /// # Errors
    ///
    /// Returns an error when the path is blank or contains a null byte.
    pub fn new(value: String) -> Result<Self, BatchValidationError> {
        validate_identity("relative_path", &value)?;
        Ok(Self(value))
    }

    /// Return the caller-provided path identity.
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }

    pub(crate) fn into_string(self) -> String {
        self.0
    }
}

pub(crate) fn validate_identity(field_name: &str, value: &str) -> Result<(), BatchValidationError> {
    if value.trim().is_empty() {
        return Err(BatchValidationError::new(format!(
            "{field_name} must not be blank"
        )));
    }
    if value.contains('\0') {
        return Err(BatchValidationError::new(format!(
            "{field_name} must not contain a null byte"
        )));
    }
    Ok(())
}

/// One already-read Markdown document submitted for deterministic analysis.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DocumentInput {
    document_id: DocumentId,
    relative_path: RelativeVaultPath,
    text: String,
}

impl DocumentInput {
    /// Create one typed document input.
    ///
    /// # Errors
    ///
    /// Returns an error when the document exceeds the bounded native input size.
    pub fn new(
        document_id: DocumentId,
        relative_path: RelativeVaultPath,
        text: String,
    ) -> Result<Self, BatchValidationError> {
        if text.len() > MAX_DOCUMENT_BYTES {
            return Err(BatchValidationError::new(format!(
                "document {} exceeds the {} byte native analysis limit",
                document_id.as_str(),
                MAX_DOCUMENT_BYTES
            )));
        }
        Ok(Self {
            document_id,
            relative_path,
            text,
        })
    }
}

/// Coarse-grained batch passed from Python to the pure Rust compute core.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DocumentBatch {
    documents: Vec<DocumentInput>,
}

impl DocumentBatch {
    /// Validate batch cardinality and total input bytes.
    ///
    /// # Errors
    ///
    /// Returns an error when the batch exceeds the configured deterministic bounds.
    pub fn new(documents: Vec<DocumentInput>) -> Result<Self, BatchValidationError> {
        if documents.len() > MAX_DOCUMENTS_PER_BATCH {
            return Err(BatchValidationError::new(format!(
                "document batch exceeds the {MAX_DOCUMENTS_PER_BATCH} item limit"
            )));
        }
        let total_bytes = documents.iter().try_fold(0_usize, |total, document| {
            total
                .checked_add(document.text.len())
                .ok_or_else(|| BatchValidationError::new("document batch byte count overflow"))
        })?;
        if total_bytes > MAX_BATCH_BYTES {
            return Err(BatchValidationError::new(format!(
                "document batch exceeds the {MAX_BATCH_BYTES} byte limit"
            )));
        }
        Ok(Self { documents })
    }
}

/// Invalid coarse-grained input rejected before any document compute runs.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BatchValidationError {
    message: String,
}

impl BatchValidationError {
    fn new(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
        }
    }
}

impl Display for BatchValidationError {
    fn fmt(&self, formatter: &mut Formatter<'_>) -> std::fmt::Result {
        formatter.write_str(&self.message)
    }
}

impl Error for BatchValidationError {}

/// Byte offsets into the original UTF-8 document text.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct SourceRange {
    /// Inclusive byte start.
    pub start: usize,
    /// Exclusive byte end.
    pub end: usize,
}

impl SourceRange {
    const fn new(start: usize, end: usize) -> Self {
        Self { start, end }
    }
}

/// One deterministic top-level frontmatter entry in source order.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct FrontmatterEntry {
    /// Exact trimmed key spelling.
    pub key: String,
    /// Parsed scalar or flat scalar sequence.
    pub value: FrontmatterValue,
}

/// Frontmatter value types supported by the current Python-compatible parser.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(tag = "kind", content = "value", rename_all = "snake_case")]
pub enum FrontmatterValue {
    /// Unquoted or quoted text.
    String(String),
    /// Canonical integer lexeme, preserved for arbitrary-precision Python conversion.
    Integer(String),
    /// Canonical float lexeme, preserved for Python-compatible conversion.
    Float(String),
    /// Boolean scalar.
    Boolean(bool),
    /// Explicit null scalar.
    Null,
    /// Flat YAML-style list supported by the current parser.
    Sequence(Vec<FrontmatterScalar>),
}

/// Scalar value allowed inside a frontmatter sequence.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(tag = "kind", content = "value", rename_all = "snake_case")]
pub enum FrontmatterScalar {
    /// Text scalar.
    String(String),
    /// Canonical integer lexeme.
    Integer(String),
    /// Canonical float lexeme.
    Float(String),
    /// Boolean scalar.
    Boolean(bool),
    /// Explicit null scalar.
    Null,
}

impl From<FrontmatterScalar> for FrontmatterValue {
    fn from(value: FrontmatterScalar) -> Self {
        match value {
            FrontmatterScalar::String(text) => Self::String(text),
            FrontmatterScalar::Integer(integer) => Self::Integer(integer),
            FrontmatterScalar::Float(float) => Self::Float(float),
            FrontmatterScalar::Boolean(boolean) => Self::Boolean(boolean),
            FrontmatterScalar::Null => Self::Null,
        }
    }
}

/// One ATX heading observed outside a fenced code block.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct HeadingEvent {
    /// Heading level from one through six.
    pub level: u8,
    /// Trimmed heading text after the marker.
    pub text: String,
    /// One-based line number in the original document.
    pub line_number: usize,
    /// Original line byte range without its line ending.
    pub source_range: SourceRange,
}

/// Successful deterministic analysis of one Markdown document.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct DocumentAnalysis {
    /// Version of this analysis schema and structural algorithm.
    pub analysis_version: u16,
    /// Whether the first logical line opened a frontmatter block.
    pub has_frontmatter: bool,
    /// Parsed top-level frontmatter in source order.
    pub frontmatter: Vec<FrontmatterEntry>,
    /// Python-compatible body text returned by the current parser contract.
    pub body: String,
    /// Original frontmatter block range, including delimiters and closing line ending.
    pub frontmatter_source_range: Option<SourceRange>,
    /// Original frontmatter payload range, excluding delimiter lines.
    pub frontmatter_content_range: Option<SourceRange>,
    /// Original body range before line-ending normalization.
    pub body_source_range: SourceRange,
    /// Deterministically ordered structural heading events.
    pub headings: Vec<HeadingEvent>,
}

/// Stable machine-readable error category for one document analysis failure.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum AnalysisErrorCode {
    /// Frontmatter could not be parsed under the canonical compatibility contract.
    FrontmatterParseError,
}

/// Structured failure returned for one item without aborting the rest of the batch.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct AnalysisFailure {
    /// Stable error code.
    pub code: AnalysisErrorCode,
    /// Compatibility-preserving human-readable message.
    pub message: String,
    /// Whether callers may repair the source and retry.
    pub recoverable: bool,
}

/// One success or failure in the same order as the submitted documents.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(tag = "status", rename_all = "snake_case")]
pub enum DocumentOutcome {
    /// Successful analysis.
    Success {
        /// Caller-provided document identity.
        document_id: DocumentId,
        /// Caller-provided path identity.
        relative_path: RelativeVaultPath,
        /// Complete deterministic analysis result.
        analysis: DocumentAnalysis,
    },
    /// Document-local parse failure.
    Error {
        /// Caller-provided document identity.
        document_id: DocumentId,
        /// Caller-provided path identity.
        relative_path: RelativeVaultPath,
        /// Structured failure details.
        error: AnalysisFailure,
    },
}

/// Coarse-grained result returned by one native batch call.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct DocumentBatchResult {
    /// Python/Rust compute contract version.
    pub contract_version: u16,
    /// Document-analysis schema version.
    pub analysis_version: u16,
    /// Per-document outcomes in request order.
    pub results: Vec<DocumentOutcome>,
}

/// Analyze every document deterministically without performing I/O or persistence.
#[must_use]
pub fn analyze_batch(batch: DocumentBatch) -> DocumentBatchResult {
    let results = batch
        .documents
        .into_iter()
        .map(|document| {
            let DocumentInput {
                document_id,
                relative_path,
                text,
            } = document;
            match analyze_document(text) {
                Ok(analysis) => DocumentOutcome::Success {
                    document_id,
                    relative_path,
                    analysis,
                },
                Err(error) => DocumentOutcome::Error {
                    document_id,
                    relative_path,
                    error: AnalysisFailure {
                        code: AnalysisErrorCode::FrontmatterParseError,
                        message: error.message,
                        recoverable: true,
                    },
                },
            }
        })
        .collect();
    DocumentBatchResult {
        contract_version: ComputeContractVersion::CURRENT.value(),
        analysis_version: DOCUMENT_ANALYSIS_VERSION,
        results,
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct ParseError {
    message: String,
}

impl ParseError {
    fn frontmatter(message: impl Into<String>) -> Self {
        Self {
            message: message.into(),
        }
    }
}

#[derive(Debug, Clone, Copy)]
struct LogicalLine<'text> {
    text: &'text str,
    start: usize,
    end: usize,
    ending_end: usize,
}

fn analyze_document(text: String) -> Result<DocumentAnalysis, ParseError> {
    let mut lines = logical_lines(&text).enumerate().peekable();
    let Some((_, opening)) = lines
        .peek()
        .copied()
        .filter(|(_, line)| line.text.trim() == "---")
    else {
        let headings = extract_headings(lines);
        let text_len = text.len();
        return Ok(DocumentAnalysis {
            analysis_version: DOCUMENT_ANALYSIS_VERSION,
            has_frontmatter: false,
            frontmatter: Vec::new(),
            body: text,
            frontmatter_source_range: None,
            frontmatter_content_range: None,
            body_source_range: SourceRange::new(0, text_len),
            headings,
        });
    };
    lines.next();
    let (_, closing) = lines
        .find(|(_, line)| line.text.trim() == "---")
        .ok_or_else(|| {
            ParseError::frontmatter("FRONTMATTER_PARSE_ERROR: unterminated frontmatter")
        })?;
    let frontmatter = parse_frontmatter_lines(&text[opening.ending_end..closing.start])?;
    let body_start = closing.ending_end;
    let mut body = String::with_capacity(text.len() - body_start);
    let headings = extract_headings(lines.inspect(|(_, line)| {
        if line.start != body_start {
            body.push('\n');
        }
        body.push_str(line.text);
    }));
    if text.ends_with('\n') && !body.is_empty() {
        body.push('\n');
    }
    Ok(DocumentAnalysis {
        analysis_version: DOCUMENT_ANALYSIS_VERSION,
        has_frontmatter: true,
        frontmatter,
        body,
        frontmatter_source_range: Some(SourceRange::new(0, body_start)),
        frontmatter_content_range: Some(SourceRange::new(opening.ending_end, closing.start)),
        body_source_range: SourceRange::new(body_start, text.len()),
        headings,
    })
}

fn logical_lines(text: &str) -> impl Iterator<Item = LogicalLine<'_>> {
    let mut characters = text.char_indices().peekable();
    let mut start = 0;
    std::iter::from_fn(move || {
        if start >= text.len() {
            return None;
        }
        let mut end = text.len();
        let mut ending_end = end;
        for (index, ch) in characters.by_ref() {
            if matches!(
                ch,
                '\r' | '\n' | '\u{000B}' | '\u{000C}' | '\u{001C}'
                    ..='\u{001E}' | '\u{0085}' | '\u{2028}' | '\u{2029}'
            ) {
                end = index;
                ending_end = index + ch.len_utf8();
                if ch == '\r' && characters.next_if(|(_, next)| *next == '\n').is_some() {
                    ending_end += 1;
                }
                break;
            }
        }
        let line = LogicalLine {
            text: &text[start..end],
            start,
            end,
            ending_end,
        };
        start = ending_end;
        Some(line)
    })
}

fn parse_frontmatter_lines(text: &str) -> Result<Vec<FrontmatterEntry>, ParseError> {
    let mut entries = Vec::<FrontmatterEntry>::new();
    let mut keys = BTreeSet::<&str>::new();
    let mut active_list_index = None::<usize>;

    for line in logical_lines(text) {
        let stripped = line.text.trim();
        if stripped.is_empty() || stripped.starts_with('#') {
            continue;
        }
        if let Some(index) = active_list_index
            && let Some(raw_item) = stripped.strip_prefix('-')
        {
            let item = parse_scalar(raw_item.trim());
            if let Some(FrontmatterEntry {
                value: FrontmatterValue::Sequence(items),
                ..
            }) = entries.get_mut(index)
            {
                items.push(item);
            }
            continue;
        }
        if line.text != line.text.trim_start() {
            continue;
        }
        active_list_index = None;
        let Some((raw_key, raw_value)) = line.text.split_once(':') else {
            continue;
        };
        let key = raw_key.trim();
        if key.is_empty() {
            continue;
        }
        if !keys.insert(key) {
            return Err(ParseError::frontmatter(format!(
                "FRONTMATTER_PARSE_ERROR: duplicate top-level key: {key}"
            )));
        }
        let value_text = raw_value.trim();
        let value = if value_text.is_empty() {
            FrontmatterValue::Sequence(Vec::new())
        } else if value_text.starts_with('[') && value_text.ends_with(']') {
            FrontmatterValue::Sequence(parse_inline_list(value_text))
        } else {
            FrontmatterValue::from(parse_scalar(value_text))
        };
        entries.push(FrontmatterEntry {
            key: key.to_owned(),
            value,
        });
        if value_text.is_empty() {
            active_list_index = entries.len().checked_sub(1);
        }
    }
    Ok(entries)
}

fn parse_inline_list(value: &str) -> Vec<FrontmatterScalar> {
    let inner = &value[1..value.len() - 1];
    if inner.trim().is_empty() {
        return Vec::new();
    }
    let mut items = Vec::new();
    let mut quote = None::<char>;
    let mut escaped = false;
    let mut depth = 0_usize;
    let mut start = 0_usize;

    for (index, character) in inner.char_indices() {
        if let Some(active_quote) = quote {
            if character == active_quote && !escaped {
                quote = None;
            }
            escaped = character == '\\' && !escaped;
            continue;
        }
        if matches!(character, '\'' | '"') {
            quote = Some(character);
            escaped = false;
            continue;
        }
        match character {
            '[' | '{' | '(' => depth += 1,
            ']' | '}' | ')' => depth = depth.saturating_sub(1),
            ',' if depth == 0 => {
                items.push(parse_scalar(inner[start..index].trim()));
                start = index + character.len_utf8();
            }
            _ => {}
        }
    }
    items.push(parse_scalar(inner[start..].trim()));
    items
}

fn parse_scalar(raw: &str) -> FrontmatterScalar {
    let value = raw.trim();
    if value.len() >= 2 && value.starts_with('\'') && value.ends_with('\'') {
        return FrontmatterScalar::String(value[1..value.len() - 1].replace("''", "'"));
    }
    if value.len() >= 2 && value.starts_with('"') && value.ends_with('"') {
        return FrontmatterScalar::String(value[1..value.len() - 1].to_owned());
    }
    if value.is_empty() || value == "~" || value.eq_ignore_ascii_case("null") {
        return FrontmatterScalar::Null;
    }
    if value.eq_ignore_ascii_case("true") {
        return FrontmatterScalar::Boolean(true);
    }
    if value.eq_ignore_ascii_case("false") {
        return FrontmatterScalar::Boolean(false);
    }
    if is_integer_lexeme(value) {
        return FrontmatterScalar::Integer(value.to_owned());
    }
    if is_float_lexeme(value) {
        return FrontmatterScalar::Float(value.to_owned());
    }
    FrontmatterScalar::String(value.to_owned())
}

fn is_integer_lexeme(value: &str) -> bool {
    canonical_unsigned_integer(strip_numeric_sign(value))
}

fn is_float_lexeme(value: &str) -> bool {
    let unsigned = strip_numeric_sign(value);
    if let Some((whole, fraction)) = unsigned.split_once('.') {
        return !fraction.is_empty()
            && !fraction.contains(['.', 'e', 'E'])
            && canonical_unsigned_integer(whole)
            && fraction.bytes().all(|byte| byte.is_ascii_digit());
    }

    let exponent_index = unsigned.find(['e', 'E']);
    let Some(index) = exponent_index else {
        return false;
    };
    let mantissa = &unsigned[..index];
    let exponent = &unsigned[index + 1..];
    if exponent.contains(['e', 'E']) {
        return false;
    }
    let exponent_digits = strip_numeric_sign(exponent);
    canonical_unsigned_integer(mantissa)
        && !exponent_digits.is_empty()
        && exponent_digits.bytes().all(|byte| byte.is_ascii_digit())
}

fn strip_numeric_sign(value: &str) -> &str {
    value
        .strip_prefix('+')
        .or_else(|| value.strip_prefix('-'))
        .unwrap_or(value)
}

fn canonical_unsigned_integer(value: &str) -> bool {
    if value == "0" {
        return true;
    }
    let mut bytes = value.bytes();
    let Some(first) = bytes.next() else {
        return false;
    };
    matches!(first, b'1'..=b'9') && bytes.all(|byte| byte.is_ascii_digit())
}

#[derive(Debug, Clone, Copy)]
struct Fence {
    marker: char,
    minimum_length: usize,
}

fn extract_headings<'a>(
    lines: impl Iterator<Item = (usize, LogicalLine<'a>)>,
) -> Vec<HeadingEvent> {
    let mut headings = Vec::new();
    let mut fence = None::<Fence>;
    for (index, line) in lines {
        if let Some(active_fence) = fence {
            if closes_fence(line.text, active_fence) {
                fence = None;
            }
            continue;
        }
        if let Some(opening_fence) = opening_fence(line.text) {
            fence = Some(opening_fence);
            continue;
        }
        if let Some((level, heading_text)) = parse_atx_heading(line.text) {
            headings.push(HeadingEvent {
                level,
                text: heading_text.to_owned(),
                line_number: index + 1,
                source_range: SourceRange::new(line.start, line.end),
            });
        }
    }
    headings
}

fn opening_fence(line: &str) -> Option<Fence> {
    let content = strip_up_to_three_spaces(line)?;
    let marker = content.chars().next()?;
    if !matches!(marker, '`' | '~') {
        return None;
    }
    let length = content
        .chars()
        .take_while(|character| *character == marker)
        .count();
    (length >= 3).then_some(Fence {
        marker,
        minimum_length: length,
    })
}

fn closes_fence(line: &str, fence: Fence) -> bool {
    let Some(content) = strip_up_to_three_spaces(line) else {
        return false;
    };
    let length = content
        .chars()
        .take_while(|character| *character == fence.marker)
        .count();
    if length < fence.minimum_length {
        return false;
    }
    content.chars().skip(length).all(char::is_whitespace)
}

fn strip_up_to_three_spaces(line: &str) -> Option<&str> {
    let leading_spaces = line.bytes().take_while(|byte| *byte == b' ').count();
    if leading_spaces > 3 {
        return None;
    }
    Some(&line[leading_spaces..])
}

fn parse_atx_heading(line: &str) -> Option<(u8, &str)> {
    let content = strip_up_to_three_spaces(line)?;
    let marker_count = content.bytes().take_while(|byte| *byte == b'#').count();
    if !(1..=6).contains(&marker_count) {
        return None;
    }
    let remainder = &content[marker_count..];
    if remainder.is_empty() {
        return u8::try_from(marker_count).ok().map(|level| (level, ""));
    }
    let first = remainder.chars().next()?;
    if !first.is_whitespace() {
        return None;
    }
    u8::try_from(marker_count)
        .ok()
        .map(|level| (level, remainder.trim()))
}

#[cfg(test)]
mod tests {
    use super::{
        DocumentBatch, DocumentId, DocumentInput, DocumentOutcome, RelativeVaultPath, analyze_batch,
    };

    fn input(document_id: &str, text: &str) -> DocumentInput {
        let document_id_result = DocumentId::new(document_id.to_owned());
        let path_result = RelativeVaultPath::new(format!("Contexts/{document_id}.md"));
        match (document_id_result, path_result) {
            (Ok(identifier), Ok(path)) => {
                let input_result = DocumentInput::new(identifier, path, text.to_owned());
                match input_result {
                    Ok(document) => document,
                    Err(error) => unreachable!("valid test input rejected: {error}"),
                }
            }
            (Err(error), _) | (_, Err(error)) => {
                unreachable!("valid test identity rejected: {error}")
            }
        }
    }

    fn one_outcome(text: &str) -> DocumentOutcome {
        let batch_result = DocumentBatch::new(vec![input("case", text)]);
        let batch = match batch_result {
            Ok(batch) => batch,
            Err(error) => unreachable!("valid test batch rejected: {error}"),
        };
        let result = analyze_batch(batch);
        let mut outcomes = result.results.into_iter();
        let outcome = outcomes.next();
        assert!(outcomes.next().is_none());
        match outcome {
            Some(value) => value,
            None => unreachable!("one input must produce one outcome"),
        }
    }

    #[test]
    fn headings_inside_fences_are_not_structural_events() {
        let outcome =
            one_outcome("---\ntitle: Case\n---\n# Visible\n```md\n## Hidden\n```\n  ### Nested\n");
        match outcome {
            DocumentOutcome::Success { analysis, .. } => {
                let headings = analysis
                    .headings
                    .iter()
                    .map(|heading| (heading.level, heading.text.as_str(), heading.line_number))
                    .collect::<Vec<_>>();
                assert_eq!(headings, vec![(1, "Visible", 4), (3, "Nested", 8)]);
            }
            DocumentOutcome::Error { error, .. } => {
                unreachable!("unexpected parse failure: {}", error.message)
            }
        }
    }
}
