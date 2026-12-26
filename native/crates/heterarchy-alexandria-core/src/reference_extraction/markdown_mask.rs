use fancy_regex::Regex as FancyRegex;
use regex::Regex;

use super::types::{ReferenceBatchError, ReferenceSourceRange};
use crate::text_compat::trim_python_whitespace;

const HTML_COMMENT_PATTERN: &str = r"(?s)<!--.*?-->";
const OBSIDIAN_COMMENT_PATTERN: &str = r"(?s)%%.*?%%";
const INLINE_CODE_PATTERN: &str = r"(?s)(`+).*?\1";
const WIKILINK_PATTERN: &str = r"\[\[([^\]|#]+)(?:#[^\]|]+)?(?:\|[^\]]+)?\]\]";

pub(super) struct ExtractionPatterns {
    html_comment: Regex,
    obsidian_comment: Regex,
    inline_code: FancyRegex,
    pub(super) wikilink: Regex,
}

impl ExtractionPatterns {
    pub(super) fn compile() -> Result<Self, ReferenceBatchError> {
        Ok(Self {
            html_comment: compile_regex("HTML comment", HTML_COMMENT_PATTERN)?,
            obsidian_comment: compile_regex("Obsidian comment", OBSIDIAN_COMMENT_PATTERN)?,
            inline_code: FancyRegex::new(INLINE_CODE_PATTERN).map_err(|error| {
                ReferenceBatchError::new(format!("invalid inline-code regex: {error}"))
            })?,
            wikilink: compile_regex("wikilink", WIKILINK_PATTERN)?,
        })
    }
}

fn compile_regex(name: &str, pattern: &str) -> Result<Regex, ReferenceBatchError> {
    Regex::new(pattern)
        .map_err(|error| ReferenceBatchError::new(format!("invalid {name} regex: {error}")))
}

#[derive(Debug)]
pub(super) struct OriginalTextIndex {
    byte_offsets: Vec<usize>,
}

impl OriginalTextIndex {
    pub(super) fn new(text: &str) -> Self {
        let mut byte_offsets = text
            .char_indices()
            .map(|(offset, _)| offset)
            .collect::<Vec<_>>();
        byte_offsets.push(text.len());
        Self { byte_offsets }
    }

    fn byte_to_char(&self, byte_offset: usize) -> Result<usize, ReferenceBatchError> {
        self.byte_offsets.binary_search(&byte_offset).map_err(|_| {
            ReferenceBatchError::new(format!(
                "reference range is not on an original character boundary: {byte_offset}"
            ))
        })
    }
}

#[derive(Debug, Default)]
pub(super) struct MappedText {
    pub(super) text: String,
    /// Original byte offset of every visible byte.
    origins: Vec<usize>,
}

impl MappedText {
    fn append_original_range(&mut self, original: &str, start: usize, end: usize) {
        self.text.push_str(&original[start..end]);
        self.origins.extend(start..end);
    }

    fn append_synthetic_newline(&mut self, original_newline_byte: usize) {
        self.text.push('\n');
        self.origins.push(original_newline_byte);
    }

    fn without_regular_matches(&self, pattern: &Regex) -> Self {
        self.without_ranges(
            pattern
                .find_iter(&self.text)
                .map(|matched| (matched.start(), matched.end())),
        )
    }

    fn without_fancy_matches(&self, pattern: &FancyRegex) -> Result<Self, ReferenceBatchError> {
        let mut ranges = Vec::new();
        for matched in pattern.find_iter(&self.text) {
            let matched = matched.map_err(|error| {
                ReferenceBatchError::new(format!("inline-code regex execution failed: {error}"))
            })?;
            ranges.push((matched.start(), matched.end()));
        }
        Ok(self.without_ranges(ranges))
    }

    fn without_ranges(&self, ranges: impl IntoIterator<Item = (usize, usize)>) -> Self {
        let mut result = Self::default();
        let mut cursor = 0_usize;
        for (start, end) in ranges {
            result.append_mapped_range(self, cursor, start);
            cursor = end;
        }
        result.append_mapped_range(self, cursor, self.text.len());
        result
    }

    fn append_mapped_range(&mut self, source: &Self, start: usize, end: usize) {
        if start >= end {
            return;
        }
        self.text.push_str(&source.text[start..end]);
        self.origins.extend_from_slice(&source.origins[start..end]);
    }

    pub(super) fn source_range(
        &self,
        visible_start: usize,
        visible_end: usize,
        original: &OriginalTextIndex,
    ) -> Result<ReferenceSourceRange, ReferenceBatchError> {
        if visible_start >= visible_end || visible_end > self.text.len() {
            return Err(ReferenceBatchError::new("invalid visible reference range"));
        }
        let byte_start = self.origins[visible_start];
        let byte_end = self.origins[visible_end - 1] + 1;
        Ok(ReferenceSourceRange {
            char_start: original.byte_to_char(byte_start)?,
            char_end: original.byte_to_char(byte_end)?,
            byte_start,
            byte_end,
        })
    }
}

pub(super) fn linkable_markdown(
    body: &str,
    patterns: &ExtractionPatterns,
) -> Result<MappedText, ReferenceBatchError> {
    let mut visible = MappedText::default();
    let mut fence_character = None::<char>;
    let mut fence_length = 0_usize;
    for line in logical_lines(body) {
        let line_text = &body[line.start..line.end_with_ending];
        let stripped = line_text.trim_start_matches([' ', '\t']);
        if let Some(character) = fence_character {
            let closing = trim_python_whitespace(stripped.trim_end_matches(['\r', '\n']));
            if !closing.is_empty()
                && closing.chars().all(|candidate| candidate == character)
                && closing.chars().count() >= fence_length
            {
                fence_character = None;
                fence_length = 0;
            }
            append_hidden_line(&mut visible, body, line);
            continue;
        }
        if let Some((character, length)) = opening_fence(line_text) {
            fence_character = Some(character);
            fence_length = length;
            append_hidden_line(&mut visible, body, line);
            continue;
        }
        if line_text.starts_with("    ") || line_text.starts_with('\t') {
            append_hidden_line(&mut visible, body, line);
            continue;
        }
        visible.append_original_range(body, line.start, line.end_with_ending);
    }
    let visible = visible.without_regular_matches(&patterns.html_comment);
    let visible = visible.without_regular_matches(&patterns.obsidian_comment);
    visible.without_fancy_matches(&patterns.inline_code)
}

#[derive(Debug, Clone, Copy)]
struct LogicalLine {
    start: usize,
    end_with_ending: usize,
}

fn logical_lines(text: &str) -> Vec<LogicalLine> {
    let mut lines = Vec::new();
    let mut line_start = 0_usize;
    let mut characters = text.char_indices().peekable();
    while let Some((index, character)) = characters.next() {
        let ending_end = match character {
            '\r' => {
                if matches!(characters.peek(), Some((_, '\n'))) {
                    characters
                        .next()
                        .map_or(index + 1, |(next_index, next)| next_index + next.len_utf8())
                } else {
                    index + character.len_utf8()
                }
            }
            '\n' | '\u{000B}' | '\u{000C}' | '\u{001C}' | '\u{001D}' | '\u{001E}' | '\u{0085}'
            | '\u{2028}' | '\u{2029}' => index + character.len_utf8(),
            _ => continue,
        };
        lines.push(LogicalLine {
            start: line_start,
            end_with_ending: ending_end,
        });
        line_start = ending_end;
    }
    if line_start < text.len() {
        lines.push(LogicalLine {
            start: line_start,
            end_with_ending: text.len(),
        });
    }
    lines
}

fn opening_fence(line: &str) -> Option<(char, usize)> {
    let mut byte_index = 0_usize;
    let mut prefix_length = 0_usize;
    while prefix_length < 3 {
        let byte = line.as_bytes().get(byte_index).copied();
        if matches!(byte, Some(b' ' | b'\t')) {
            byte_index += 1;
            prefix_length += 1;
        } else {
            break;
        }
    }
    let marker = char::from(*line.as_bytes().get(byte_index)?);
    if !matches!(marker, '`' | '~') {
        return None;
    }
    let length = line[byte_index..]
        .chars()
        .take_while(|candidate| *candidate == marker)
        .count();
    (length >= 3).then_some((marker, length))
}

fn append_hidden_line(visible: &mut MappedText, body: &str, line: LogicalLine) {
    let line_text = &body[line.start..line.end_with_ending];
    if line_text.ends_with('\n') {
        visible.append_synthetic_newline(line.end_with_ending - 1);
    }
}
