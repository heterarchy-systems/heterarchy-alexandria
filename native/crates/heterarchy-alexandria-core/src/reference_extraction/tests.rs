use super::{
    EdgeSourceKind, FrontmatterEdgeInput, ReferenceBatch, ReferenceDocumentInput, ReferenceKind,
    extract_reference_batch,
};
use crate::document_analysis::{DocumentId, RelativeVaultPath};

fn document(body: &str, frontmatter_edges: Vec<FrontmatterEdgeInput>) -> ReferenceDocumentInput {
    let note_id = match DocumentId::new("current".to_owned()) {
        Ok(value) => value,
        Err(error) => unreachable!("valid note id rejected: {error}"),
    };
    let relative_path = match RelativeVaultPath::new("Alexandria/Contexts/Current.md".to_owned()) {
        Ok(value) => value,
        Err(error) => unreachable!("valid source path rejected: {error}"),
    };
    match ReferenceDocumentInput::new(
        note_id,
        relative_path,
        "Alexandria".to_owned(),
        body.to_owned(),
        frontmatter_edges,
    ) {
        Ok(value) => value,
        Err(error) => unreachable!("valid reference input rejected: {error}"),
    }
}

#[test]
fn extracts_alias_heading_embed_and_source_ranges() {
    let body = "Read [[Prompts/Research#Scope|research]] and ![[Assets/Diagram]].";
    let batch = match ReferenceBatch::new(vec![document(body, Vec::new())]) {
        Ok(value) => value,
        Err(error) => unreachable!("valid batch rejected: {error}"),
    };
    let result = match extract_reference_batch(batch) {
        Ok(value) => value,
        Err(error) => unreachable!("reference extraction failed: {error}"),
    };
    let document = &result.results[0];
    assert_eq!(document.references.len(), 2);
    assert_eq!(document.references[0].heading.as_deref(), Some("Scope"));
    assert_eq!(document.references[0].alias.as_deref(), Some("research"));
    assert_eq!(document.references[1].kind, ReferenceKind::Embed);
    let range = document.references[1].source_range;
    assert_eq!(
        &body[range.byte_start..range.byte_end],
        "![[Assets/Diagram]]"
    );
    assert_eq!(document.edges.len(), 2);
}

#[test]
fn ignores_comments_inline_code_fences_and_indented_code() {
    let body = concat!(
        "Visible [[Contexts/Source]].\n",
        "`inline [[Inline]]`\n",
        "<!-- [[HTML]] -->\n",
        "%% [[Obsidian]] %%\n",
        "```md\n[[Fenced]]\n```\n",
        "    [[Indented]]\n"
    );
    let batch = match ReferenceBatch::new(vec![document(body, Vec::new())]) {
        Ok(value) => value,
        Err(error) => unreachable!("valid batch rejected: {error}"),
    };
    let result = match extract_reference_batch(batch) {
        Ok(value) => value,
        Err(error) => unreachable!("reference extraction failed: {error}"),
    };
    assert_eq!(result.results[0].references.len(), 1);
    assert_eq!(
        result.results[0].edges[0].target_path,
        "Alexandria/Contexts/Source.md"
    );
}

#[test]
fn frontmatter_order_precedes_deduplicated_body_edges() {
    let frontmatter = match FrontmatterEdgeInput::new(
        Some("START_HERE.md".to_owned()),
        Some("start".to_owned()),
        "cites".to_owned(),
        "source_refs".to_owned(),
    ) {
        Ok(value) => value,
        Err(error) => unreachable!("valid frontmatter edge rejected: {error}"),
    };
    let body = "[[START_HERE]] [[START_HERE]] [[Alexandria/Contexts/Current]]";
    let batch = match ReferenceBatch::new(vec![document(body, vec![frontmatter])]) {
        Ok(value) => value,
        Err(error) => unreachable!("valid batch rejected: {error}"),
    };
    let result = match extract_reference_batch(batch) {
        Ok(value) => value,
        Err(error) => unreachable!("reference extraction failed: {error}"),
    };
    let edges = &result.results[0].edges;
    assert_eq!(edges.len(), 2);
    assert_eq!(edges[0].source_kind, EdgeSourceKind::Frontmatter);
    assert_eq!(edges[1].source_kind, EdgeSourceKind::Wikilink);
    assert_eq!(result.results[0].references.len(), 3);
}

#[test]
fn frontmatter_note_id_only_emits_warning_and_empty_target_fails() {
    assert!(
        FrontmatterEdgeInput::new(None, None, "cites".to_owned(), "source_refs".to_owned())
            .is_err()
    );
    let id_only = match FrontmatterEdgeInput::new(
        None,
        Some("target-id".to_owned()),
        "cites".to_owned(),
        "source_refs".to_owned(),
    ) {
        Ok(value) => value,
        Err(error) => unreachable!("id-only frontmatter edge must construct: {error}"),
    };
    let batch = match ReferenceBatch::new(vec![document("plain body", vec![id_only])]) {
        Ok(value) => value,
        Err(error) => unreachable!("valid batch rejected: {error}"),
    };
    let result = match extract_reference_batch(batch) {
        Ok(value) => value,
        Err(error) => unreachable!("reference extraction failed: {error}"),
    };
    assert!(result.results[0].edges.is_empty());
    assert_eq!(result.results[0].warnings.len(), 1);
}
