//! Bounded breadth-first traversal over one projected graph.

use std::collections::{BTreeMap, BTreeSet, VecDeque};

use super::types::{
    GraphComputeError, GraphProjection, GraphProjectionEdge, GraphTraversalRequest,
    GraphTraversalResult, GraphTraversalVisit, TraversalDirection,
};

pub(super) fn traverse_projection(
    projection: &GraphProjection,
    traversal_requests: &[GraphTraversalRequest],
) -> Result<Vec<GraphTraversalResult>, GraphComputeError> {
    let index = GraphIndex::new(projection)?;
    Ok(traversal_requests
        .iter()
        .map(|request| index.traverse_request(request))
        .collect())
}

/// Map node identities to positions, rejecting duplicate nodes and dangling edges.
pub(super) fn index_nodes(
    projection: &GraphProjection,
) -> Result<BTreeMap<&str, usize>, GraphComputeError> {
    let mut lookup = BTreeMap::new();
    for (index, node) in projection.nodes.iter().enumerate() {
        if lookup.insert(node.note_id.as_str(), index).is_some() {
            return Err(GraphComputeError::new(format!(
                "projected node identity is duplicated: {}",
                node.note_id
            )));
        }
    }
    for edge in &projection.edges {
        for (endpoint, note_id) in [
            ("source", &edge.source_note_id),
            ("target", &edge.target_note_id),
        ] {
            if !lookup.contains_key(note_id.as_str()) {
                return Err(GraphComputeError::new(format!(
                    "projected edge {} has a missing {endpoint} node {note_id}",
                    edge.edge_id
                )));
            }
        }
    }
    Ok(lookup)
}

#[derive(Debug, Clone, Copy)]
struct IndexedNeighbor<'edge> {
    node_index: usize,
    edge: &'edge GraphProjectionEdge,
}

struct GraphIndex<'projection> {
    projection: &'projection GraphProjection,
    node_lookup: BTreeMap<&'projection str, usize>,
    outgoing: Vec<Vec<IndexedNeighbor<'projection>>>,
    incoming: Vec<Vec<IndexedNeighbor<'projection>>>,
}

impl<'projection> GraphIndex<'projection> {
    fn new(projection: &'projection GraphProjection) -> Result<Self, GraphComputeError> {
        let node_lookup = index_nodes(projection)?;
        let mut outgoing = vec![Vec::new(); projection.nodes.len()];
        let mut incoming = vec![Vec::new(); projection.nodes.len()];
        for edge in &projection.edges {
            let source_index = node_lookup[edge.source_note_id.as_str()];
            let target_index = node_lookup[edge.target_note_id.as_str()];
            outgoing[source_index].push(IndexedNeighbor {
                node_index: target_index,
                edge,
            });
            incoming[target_index].push(IndexedNeighbor {
                node_index: source_index,
                edge,
            });
        }
        Ok(Self {
            projection,
            node_lookup,
            outgoing,
            incoming,
        })
    }

    fn traverse_request(&self, request: &GraphTraversalRequest) -> GraphTraversalResult {
        let mut result = GraphTraversalResult {
            request_id: request.request_id.clone(),
            start_note_id: request.start_note_id.clone(),
            start_found: false,
            visits: Vec::new(),
            truncated: false,
        };
        let Some(start_index) = self
            .node_lookup
            .get(request.start_note_id.as_str())
            .copied()
        else {
            return result;
        };
        result.start_found = true;
        let mut visited = BTreeSet::from([start_index]);
        let mut queue = VecDeque::from([(start_index, 0_usize)]);
        while let Some((current, depth)) = queue.pop_front() {
            result.visits.push(GraphTraversalVisit {
                note_id: self.projection.nodes[current].note_id.clone(),
                depth,
            });
            if result.visits.len() >= request.max_results {
                result.truncated =
                    !queue.is_empty() || self.has_unvisited_neighbor(current, &visited, request);
                break;
            }
            if depth >= request.max_depth {
                result.truncated |= self.has_unvisited_neighbor(current, &visited, request);
                continue;
            }
            let mut neighbors = self.neighbors(current, request).collect::<Vec<_>>();
            neighbors.sort_by_key(|neighbor| self.projection.nodes[*neighbor].note_id.as_str());
            for neighbor in neighbors {
                if visited.insert(neighbor) {
                    queue.push_back((neighbor, depth.saturating_add(1)));
                }
            }
        }
        result
    }

    fn has_unvisited_neighbor(
        &self,
        current: usize,
        visited: &BTreeSet<usize>,
        request: &GraphTraversalRequest,
    ) -> bool {
        self.neighbors(current, request)
            .any(|neighbor| !visited.contains(&neighbor))
    }

    /// Nodes one allowed edge away, unordered and repeated for parallel edges.
    fn neighbors(
        &self,
        current: usize,
        request: &GraphTraversalRequest,
    ) -> impl Iterator<Item = usize> {
        let (outgoing, incoming) = (&self.outgoing[current], &self.incoming[current]);
        let (outgoing, incoming): (&[IndexedNeighbor<'_>], &[IndexedNeighbor<'_>]) =
            match request.direction {
                TraversalDirection::Outgoing => (outgoing, &[]),
                TraversalDirection::Incoming => (&[], incoming),
                TraversalDirection::Both => (outgoing, incoming),
            };
        outgoing
            .iter()
            .chain(incoming)
            .filter(|neighbor| {
                request.relations.is_empty() || request.relations.contains(&neighbor.edge.relation)
            })
            .map(|neighbor| neighbor.node_index)
    }
}
