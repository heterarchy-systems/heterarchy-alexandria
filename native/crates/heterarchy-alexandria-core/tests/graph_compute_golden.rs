//! Frozen-corpus parity for graph projection.

use heterarchy_alexandria_core::document_analysis::{DocumentId, RelativeVaultPath};
use heterarchy_alexandria_core::graph_compute::{
    GraphComputeRequest, GraphIndexStatus, GraphSourceEdge, GraphSourceNote, compute_graph,
};
use serde::Deserialize;
use serde_json::Value;

const GOLDEN_CORPUS: &str = include_str!("../../../corpora/graph_compute/v1/cases.json");

#[derive(Debug, Deserialize)]
struct GoldenCorpus {
    schema_version: u16,
    feature: String,
    cases: Vec<GoldenCase>,
}

#[derive(Debug, Deserialize)]
struct GoldenCase {
    case_id: String,
    source_notes: Vec<GoldenSourceNote>,
    source_edges: Vec<GoldenSourceEdge>,
    expected: Value,
}

#[derive(Debug, Deserialize)]
struct GoldenSourceNote {
    note_id: String,
    relative_path: String,
    alexandria_type: String,
    title: String,
    status: String,
    project: Option<String>,
    aliases: Vec<String>,
    index_status: String,
}

#[derive(Debug, Deserialize)]
struct GoldenSourceEdge {
    edge_id: String,
    source_note_id: String,
    source_path: String,
    target_note_id: Option<String>,
    target_path: String,
    relation: String,
    confidence: f64,
    source_kind: String,
}

#[test]
fn graph_compute_matches_frozen_pre_cutover_corpus() {
    let corpus: GoldenCorpus = match serde_json::from_str(GOLDEN_CORPUS) {
        Ok(value) => value,
        Err(error) => unreachable!("graph corpus must be valid JSON: {error}"),
    };
    assert_eq!(corpus.schema_version, 1);
    assert_eq!(corpus.feature, "graph_compute");

    for case in &corpus.cases {
        let request = match request_from_case(case) {
            Ok(value) => value,
            Err(error) => unreachable!("{} input conversion failed: {error}", case.case_id),
        };
        let result = compute_graph(request);
        assert_eq!(result.contract_version, 1);
        assert_eq!(result.graph_compute_version, 2);
        let encoded = match serde_json::to_value(&result) {
            Ok(value) => value,
            Err(error) => unreachable!("{} result must serialize: {error}", case.case_id),
        };
        for field in ["projection", "issues", "metrics"] {
            assert_eq!(
                encoded.get(field),
                case.expected.get(field),
                "{} field {field}",
                case.case_id
            );
        }
    }
}

fn request_from_case(case: &GoldenCase) -> Result<GraphComputeRequest, String> {
    let notes = case
        .source_notes
        .iter()
        .map(source_note)
        .collect::<Result<Vec<_>, _>>()?;
    let edges = case.source_edges.iter().map(source_edge).collect();
    GraphComputeRequest::new(notes, edges).map_err(|error| error.to_string())
}

fn source_note(value: &GoldenSourceNote) -> Result<GraphSourceNote, String> {
    let note_id = DocumentId::new(value.note_id.clone()).map_err(|error| error.to_string())?;
    let relative_path =
        RelativeVaultPath::new(value.relative_path.clone()).map_err(|error| error.to_string())?;
    Ok(GraphSourceNote {
        note_id,
        relative_path,
        alexandria_type: value.alexandria_type.clone(),
        title: value.title.clone(),
        status: value.status.clone(),
        project: value.project.clone(),
        aliases: value.aliases.clone(),
        index_status: parse_index_status(&value.index_status)?,
    })
}

fn source_edge(value: &GoldenSourceEdge) -> GraphSourceEdge {
    GraphSourceEdge {
        edge_id: value.edge_id.clone(),
        source_note_id: value.source_note_id.clone(),
        source_path: value.source_path.clone(),
        target_note_id: value.target_note_id.clone(),
        target_path: value.target_path.clone(),
        relation: value.relation.clone(),
        confidence: value.confidence,
        source_kind: value.source_kind.clone(),
    }
}

fn parse_index_status(value: &str) -> Result<GraphIndexStatus, String> {
    match value {
        "indexed" => Ok(GraphIndexStatus::Indexed),
        "stale" => Ok(GraphIndexStatus::Stale),
        "error" => Ok(GraphIndexStatus::Error),
        other => Err(format!("unknown graph index status: {other}")),
    }
}
