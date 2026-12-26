//! Python-compatible projection source normalization and target resolution.

use std::collections::{BTreeMap, BTreeSet};

use caseless::default_case_fold_str;
use unicode_normalization::UnicodeNormalization;

use super::types::{
    GRAPH_COMPUTE_VERSION, GraphComputeRequest, GraphComputeResult, GraphIndexStatus,
    GraphProjection, GraphProjectionEdge, GraphProjectionIssue, GraphProjectionIssueKind,
    GraphProjectionMetrics, GraphProjectionNode, GraphSourceEdge, GraphSourceNote,
};
use crate::ComputeContractVersion;

/// Build the healthy projection with its issues and counts.
#[must_use]
pub fn compute_graph(request: GraphComputeRequest) -> GraphComputeResult {
    let GraphComputeRequest {
        source_notes,
        source_edges,
    } = request;
    let scanned = source_notes.len().saturating_add(source_edges.len());
    let mut issues = index_error_issues(&source_notes);
    let mut notes = canonical_notes(source_notes);
    notes.retain(|note| note.index_status == GraphIndexStatus::Indexed);
    let links = LinkIndex::new(notes.iter().map(|note| {
        LinkTarget {
            note_id: note.note_id.as_str(),
            relative_path: note.relative_path.as_str(),
            title: &note.title,
            aliases: &note.aliases,
            project: note
                .project
                .as_deref()
                .filter(|_| note.alexandria_type == "context"),
        }
    }));
    let edges = projection_edges(canonical_edges(source_edges), &links, &mut issues);
    issues.sort_by(issue_sort_key);
    let projection = GraphProjection {
        nodes: notes.into_iter().map(projection_node).collect(),
        edges,
    };
    let indexed = projection
        .nodes
        .len()
        .saturating_add(projection.edges.len());
    let metrics = GraphProjectionMetrics {
        scanned,
        indexed,
        updated: 0,
        skipped: scanned.saturating_sub(indexed),
        errors: issues.len(),
    };
    GraphComputeResult {
        contract_version: ComputeContractVersion::CURRENT.value(),
        graph_compute_version: GRAPH_COMPUTE_VERSION,
        projection,
        issues,
        metrics,
    }
}

fn canonical_notes(mut notes: Vec<GraphSourceNote>) -> Vec<GraphSourceNote> {
    notes.sort_by(|left, right| note_sort_key(left).cmp(&note_sort_key(right)));
    notes.dedup_by(|right, left| right.note_id == left.note_id);
    notes
}

fn note_sort_key(note: &GraphSourceNote) -> (&str, &str, &str, &str, Option<&str>, u8) {
    (
        note.note_id.as_str(),
        note.relative_path.as_str(),
        note.title.as_str(),
        note.status.as_str(),
        note.project.as_deref(),
        index_status_rank(note.index_status),
    )
}

const fn index_status_rank(status: GraphIndexStatus) -> u8 {
    match status {
        GraphIndexStatus::Indexed => 0,
        GraphIndexStatus::Stale => 1,
        GraphIndexStatus::Error => 2,
    }
}

fn canonical_edges(mut edges: Vec<GraphSourceEdge>) -> Vec<GraphSourceEdge> {
    edges.sort_by(|left, right| edge_sort_key(left).cmp(&edge_sort_key(right)));
    edges.dedup_by(|right, left| right.edge_id == left.edge_id);
    edges
}

fn edge_sort_key(edge: &GraphSourceEdge) -> (&str, &str, &str, &str, &str, &str, u64) {
    (
        edge.edge_id.as_str(),
        edge.source_note_id.as_str(),
        edge.target_note_id.as_deref().unwrap_or(""),
        edge.target_path.as_str(),
        edge.relation.as_str(),
        edge.source_kind.as_str(),
        edge.confidence.to_bits(),
    )
}

/// Borrowed note fields an edge may name its target by.
#[derive(Debug, Clone, Copy)]
pub(crate) struct LinkTarget<'note> {
    pub(crate) note_id: &'note str,
    pub(crate) relative_path: &'note str,
    pub(crate) title: &'note str,
    pub(crate) aliases: &'note [String],
    pub(crate) project: Option<&'note str>,
}

/// Outcome of resolving one raw edge target.
#[derive(Debug, Clone, Copy)]
pub(crate) enum TargetResolution<'note> {
    Resolved(LinkTarget<'note>),
    Missing,
    Ambiguous,
}

/// Healthy notes indexed by identity, canonical path, and link name.
pub(crate) struct LinkIndex<'note> {
    notes: BTreeMap<&'note str, LinkTarget<'note>>,
    paths: BTreeMap<String, TargetResolution<'note>>,
    link_names: BTreeMap<String, TargetResolution<'note>>,
}

impl<'note> LinkIndex<'note> {
    pub(crate) fn new(notes: impl IntoIterator<Item = LinkTarget<'note>>) -> Self {
        let mut index = Self {
            notes: BTreeMap::new(),
            paths: BTreeMap::new(),
            link_names: BTreeMap::new(),
        };
        for note in notes {
            index.notes.insert(note.note_id, note);
            add_target(
                &mut index.paths,
                canonical_path_key(note.relative_path),
                note,
            );
            let mut names =
                BTreeSet::from([link_name(note.relative_path), folded_trimmed(note.title)]);
            names.extend(note.aliases.iter().map(|alias| folded_trimmed(alias)));
            for name in names.into_iter().filter(|name| !name.is_empty()) {
                add_target(&mut index.link_names, name, note);
            }
        }
        index
    }

    /// Resolve legacy related wrappers strictly, then normal targets by ID, path, or link name.
    pub(crate) fn resolve(
        &self,
        source_note_id: &str,
        target_note_id: Option<&str>,
        target_path: &str,
    ) -> TargetResolution<'note> {
        // Keep malformed legacy-looking wrappers out of the permissive alias fallback.
        if target_path.starts_with("{'id'") {
            let Some((id, path)) = parse_legacy_related_target(target_path) else {
                return TargetResolution::Missing;
            };
            if source_note_id == id || target_note_id.is_some_and(|given| given != id) {
                return TargetResolution::Missing;
            }
            let project = self
                .notes
                .get(source_note_id)
                .and_then(|source| source.project);
            return match self.paths.get(&canonical_path_key(path)) {
                Some(TargetResolution::Resolved(note))
                    if note.note_id == id
                        && project.is_some_and(|p| !p.trim().is_empty())
                        && project == note.project =>
                {
                    TargetResolution::Resolved(*note)
                }
                Some(TargetResolution::Ambiguous) => TargetResolution::Ambiguous,
                _ => TargetResolution::Missing,
            };
        }
        if let Some(note) = target_note_id.and_then(|note_id| self.notes.get(note_id)) {
            return TargetResolution::Resolved(*note);
        }
        self.paths
            .get(&canonical_path_key(target_path))
            .or_else(|| self.link_names.get(&link_name(target_path)))
            .copied()
            .unwrap_or(TargetResolution::Missing)
    }
}

fn parse_legacy_related_target(target_path: &str) -> Option<(&str, &str)> {
    let value = target_path.strip_prefix("{'id': '")?;
    let (note_id, value) = value.split_once("', 'path': '")?;
    let path = value.strip_suffix("', 'relation': 'related'}.md")?;
    let uuid = note_id.len() == 36
        && note_id.bytes().enumerate().all(|(i, b)| match i {
            8 | 13 | 18 | 23 => b == b'-',
            _ => b.is_ascii_hexdigit(),
        });
    (uuid
        && path
            .strip_suffix(".md")
            .is_some_and(|stem| !stem.is_empty())
        && !path.contains(['\'', '\\'])
        && !path.split('/').any(|p| matches!(p, "" | "." | "..")))
    .then_some((note_id, path))
}

/// Record a note under a key, marking a key shared by several notes ambiguous.
fn add_target<'note>(
    targets: &mut BTreeMap<String, TargetResolution<'note>>,
    key: String,
    note: LinkTarget<'note>,
) {
    targets
        .entry(key)
        .and_modify(|resolution| *resolution = TargetResolution::Ambiguous)
        .or_insert(TargetResolution::Resolved(note));
}

fn nfc_normalized(value: &str) -> String {
    value.nfc().collect()
}

fn canonical_path_key(value: &str) -> String {
    nfc_normalized(&value.replace('\\', "/"))
}

fn folded_trimmed(value: &str) -> String {
    let normalized = nfc_normalized(value.trim());
    let folded = default_case_fold_str(&normalized);
    nfc_normalized(&folded)
}

fn link_name(path: &str) -> String {
    let canonical_path = canonical_path_key(path);
    folded_trimmed(posix_stem(&canonical_path))
}

fn posix_stem(path: &str) -> &str {
    let file_name = path.rsplit('/').next().unwrap_or(path);
    let Some(last_dot) = file_name.rfind('.') else {
        return file_name;
    };
    if last_dot == 0 || last_dot + 1 == file_name.len() {
        file_name
    } else {
        &file_name[..last_dot]
    }
}

fn projection_node(note: GraphSourceNote) -> GraphProjectionNode {
    GraphProjectionNode {
        note_id: note.note_id.into_string(),
        relative_path: note.relative_path.into_string(),
        alexandria_type: note.alexandria_type,
        title: note.title,
        status: note.status,
        project: note.project,
    }
}

fn projection_edges(
    edges: Vec<GraphSourceEdge>,
    links: &LinkIndex<'_>,
    issues: &mut Vec<GraphProjectionIssue>,
) -> Vec<GraphProjectionEdge> {
    let mut projected = Vec::new();
    for edge in edges {
        let Some(source) = links.notes.get(edge.source_note_id.as_str()) else {
            continue;
        };
        match links.resolve(
            &edge.source_note_id,
            edge.target_note_id.as_deref(),
            &edge.target_path,
        ) {
            TargetResolution::Resolved(target) => projected.push(GraphProjectionEdge {
                edge_id: edge.edge_id,
                source_note_id: edge.source_note_id,
                source_path: source.relative_path.to_owned(),
                target_note_id: target.note_id.to_owned(),
                target_path: target.relative_path.to_owned(),
                relation: edge.relation,
                confidence: edge.confidence,
                source_kind: edge.source_kind,
            }),
            TargetResolution::Ambiguous => issues.push(GraphProjectionIssue {
                kind: GraphProjectionIssueKind::AmbiguousTargetNote {
                    source_note_id: edge.source_note_id,
                    edge_id: edge.edge_id,
                },
                relative_path: edge.target_path,
                detail: "edge target matches multiple healthy Obsidian notes".to_owned(),
            }),
            TargetResolution::Missing => issues.push(GraphProjectionIssue {
                kind: GraphProjectionIssueKind::MissingTargetNote {
                    source_note_id: edge.source_note_id,
                    edge_id: edge.edge_id,
                },
                relative_path: edge.target_path,
                detail: "edge target is absent from the healthy Obsidian index".to_owned(),
            }),
        }
    }
    projected
}

fn index_error_issues(notes: &[GraphSourceNote]) -> Vec<GraphProjectionIssue> {
    notes
        .iter()
        .filter(|note| note.index_status == GraphIndexStatus::Error)
        .map(|note| GraphProjectionIssue {
            kind: GraphProjectionIssueKind::IndexError {
                note_id: note.note_id.as_str().to_owned(),
            },
            relative_path: note.relative_path.as_str().to_owned(),
            detail: "indexed note is in error state".to_owned(),
        })
        .collect()
}

fn issue_sort_key(left: &GraphProjectionIssue, right: &GraphProjectionIssue) -> std::cmp::Ordering {
    (
        left.kind.code().as_str(),
        left.relative_path.as_str(),
        left.kind.edge_id().unwrap_or_else(|| left.kind.note_id()),
    )
        .cmp(&(
            right.kind.code().as_str(),
            right.relative_path.as_str(),
            right.kind.edge_id().unwrap_or_else(|| right.kind.note_id()),
        ))
}
