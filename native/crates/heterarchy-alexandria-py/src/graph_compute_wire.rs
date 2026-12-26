use heterarchy_alexandria_core::graph_compute::{
    GRAPH_COMPUTE_VERSION, GraphComputeRequest, GraphIndexStatus, GraphSourceEdge, GraphSourceNote,
    MAX_SOURCE_EDGES, MAX_SOURCE_NOTES, compute_graph,
};
use serde::de::{Error, IgnoredAny, SeqAccess, Visitor};
use serde::{Deserialize, Deserializer};

use crate::document_batch_wire::{document_id, relative_path};
use crate::validate_contract_version;

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct GraphComputeWire {
    contract_version: u16,
    graph_compute_version: u16,
    source_notes: SourceRows<GraphSourceNoteWire, MAX_SOURCE_NOTES>,
    source_edges: SourceRows<GraphSourceEdge, MAX_SOURCE_EDGES>,
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct GraphSourceNoteWire {
    note_id: String,
    relative_path: String,
    alexandria_type: String,
    title: String,
    status: String,
    project: Option<String>,
    aliases: Vec<String>,
    index_status: GraphIndexStatus,
}

// Stop before allocating a row beyond the core's cardinality limit.
#[derive(Debug)]
struct SourceRows<T, const MAX: usize>(Vec<T>);

impl<'de, T: Deserialize<'de>, const MAX: usize> Deserialize<'de> for SourceRows<T, MAX> {
    fn deserialize<D: Deserializer<'de>>(decoder: D) -> Result<Self, D::Error> {
        decoder.deserialize_seq(Self(Vec::new()))
    }
}

impl<'de, T: Deserialize<'de>, const MAX: usize> Visitor<'de> for SourceRows<T, MAX> {
    type Value = Self;

    fn expecting(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(formatter, "at most {MAX} graph source rows")
    }

    fn visit_seq<A: SeqAccess<'de>>(mut self, mut rows: A) -> Result<Self, A::Error> {
        while self.0.len() < MAX {
            let Some(row) = rows.next_element()? else {
                return Ok(self);
            };
            self.0.push(row);
        }
        if rows.next_element::<IgnoredAny>()?.is_some() {
            return Err(A::Error::invalid_length(MAX + 1, &self));
        }
        Ok(self)
    }
}

pub(crate) fn compute_graph_payload(payload: &[u8]) -> Result<Vec<u8>, String> {
    let wire: GraphComputeWire = serde_json::from_slice(payload)
        .map_err(|error| format!("NATIVE_GRAPH_COMPUTE_INPUT_ERROR: {error}"))?;
    validate_contract_version(wire.contract_version, "NATIVE_GRAPH_COMPUTE_CONTRACT_ERROR")?;
    if wire.graph_compute_version != GRAPH_COMPUTE_VERSION {
        return Err(format!(
            "NATIVE_GRAPH_COMPUTE_CONTRACT_ERROR: expected graph compute version {GRAPH_COMPUTE_VERSION}, found {}",
            wire.graph_compute_version
        ));
    }
    let source_notes = wire
        .source_notes
        .0
        .into_iter()
        .map(graph_source_note_from_wire)
        .collect::<Result<Vec<_>, _>>()?;
    let request = GraphComputeRequest::new(source_notes, wire.source_edges.0)
        .map_err(|error| format!("NATIVE_GRAPH_COMPUTE_INPUT_ERROR: {error}"))?;
    let result = compute_graph(request);
    serde_json::to_vec(&result)
        .map_err(|error| format!("NATIVE_GRAPH_COMPUTE_OUTPUT_ERROR: {error}"))
}

fn graph_source_note_from_wire(wire: GraphSourceNoteWire) -> Result<GraphSourceNote, String> {
    let note_id = document_id(wire.note_id, "NATIVE_GRAPH_COMPUTE_INPUT_ERROR")?;
    let relative_path = relative_path(wire.relative_path, "NATIVE_GRAPH_COMPUTE_INPUT_ERROR")?;
    Ok(GraphSourceNote {
        note_id,
        relative_path,
        alexandria_type: wire.alexandria_type,
        title: wire.title,
        status: wire.status,
        project: wire.project,
        aliases: wire.aliases,
        index_status: wire.index_status,
    })
}

#[cfg(test)]
mod tests {
    use super::SourceRows;

    #[test]
    fn source_limit_rejects_excess_before_decoding_their_fields() {
        assert!(serde_json::from_str::<SourceRows<u8, 1>>("[1]").is_ok());
        let result = serde_json::from_str::<SourceRows<u8, 1>>("[1, 9999]");
        assert!(matches!(result, Err(e) if e.to_string().contains("at most 1 graph source rows")));
    }
}
