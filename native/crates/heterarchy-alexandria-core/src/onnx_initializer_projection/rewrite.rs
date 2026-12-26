use std::fmt::Write as FmtWrite;

use super::wire::{GraphScan, WireField, invalid_protobuf, scan_fields};
use super::{
    GRAPH_INITIALIZER_FIELD, MODEL_GRAPH_FIELD, ONNX_EXTERNAL_DATA_LOCATION,
    OnnxInitializerProjectionError, PROJECTION_LOCATION_PREFIX, TENSOR_DATA_LOCATION_FIELD,
    TENSOR_EXTERNAL_DATA_FIELD, TENSOR_RAW_DATA_FIELD,
};
use crate::onnx_model_policy::FieldValue;

pub(super) fn rewrite_model(
    model_fields: &[WireField<'_>],
    graphs: &[GraphScan<'_>],
) -> Result<Vec<u8>, OnnxInitializerProjectionError> {
    let mut projected_model = Vec::new();
    let mut graph_index = 0;
    for field in model_fields {
        if field.number == MODEL_GRAPH_FIELD && field.wire_type == 2 {
            let Some(graph) = graphs.get(graph_index) else {
                return Err(invalid_protobuf());
            };
            graph_index = graph_index
                .checked_add(1)
                .ok_or(OnnxInitializerProjectionError::ResourceExhausted)?;
            let rewritten = rewrite_graph(graph)?;
            append_length_field_with_key(&mut projected_model, field.key, &rewritten)?;
        } else {
            append(&mut projected_model, field.encoded)?;
        }
    }

    Ok(projected_model)
}

fn rewrite_graph(graph: &GraphScan<'_>) -> Result<Vec<u8>, OnnxInitializerProjectionError> {
    let mut rewritten = Vec::new();
    let mut tensor_index = 0;
    for (field_index, field) in graph.fields.iter().enumerate() {
        if field.number == GRAPH_INITIALIZER_FIELD && field.wire_type == 2 {
            let tensor = graph
                .tensors
                .get(tensor_index)
                .ok_or_else(invalid_protobuf)?;
            tensor_index += 1;
            if tensor.field_index != field_index {
                return Err(invalid_protobuf());
            }
            if let Some(index) = tensor.selected_index {
                let FieldValue::Bytes(tensor_bytes) = &field.value else {
                    return Err(invalid_protobuf());
                };
                let raw_length = tensor
                    .raw_data
                    .ok_or(OnnxInitializerProjectionError::InvalidInitializer)?
                    .len();
                let tensor_bytes = rewrite_tensor(tensor_bytes, index, raw_length)?;
                append_length_field_with_key(&mut rewritten, field.key, &tensor_bytes)?;
            } else {
                append(&mut rewritten, field.encoded)?;
            }
        } else {
            append(&mut rewritten, field.encoded)?;
        }
    }
    Ok(rewritten)
}

fn rewrite_tensor(
    tensor: &[u8],
    initializer_index: usize,
    raw_length: usize,
) -> Result<Vec<u8>, OnnxInitializerProjectionError> {
    let fields = scan_fields(tensor)?;
    let mut rewritten = Vec::new();
    for field in &fields {
        if (field.number == TENSOR_RAW_DATA_FIELD && field.wire_type == 2)
            || (field.number == TENSOR_DATA_LOCATION_FIELD && field.wire_type == 0)
        {
            continue;
        }
        append(&mut rewritten, field.encoded)?;
    }

    let location = projection_location(initializer_index)?;
    append_external_data_entry(&mut rewritten, "location", &location)?;
    append_external_data_entry(&mut rewritten, "offset", "0")?;
    append_external_data_entry(&mut rewritten, "length", &usize_decimal(raw_length)?)?;
    append_varint_field(
        &mut rewritten,
        TENSOR_DATA_LOCATION_FIELD,
        ONNX_EXTERNAL_DATA_LOCATION,
    )?;
    Ok(rewritten)
}

fn projection_location(index: usize) -> Result<String, OnnxInitializerProjectionError> {
    let capacity = PROJECTION_LOCATION_PREFIX
        .len()
        .checked_add(usize_decimal_length(index))
        .ok_or(OnnxInitializerProjectionError::ResourceExhausted)?;
    let mut location = String::new();
    location
        .try_reserve_exact(capacity)
        .map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?;
    location.push_str(PROJECTION_LOCATION_PREFIX);
    write!(location, "{index}").map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?;
    Ok(location)
}

fn usize_decimal(value: usize) -> Result<String, OnnxInitializerProjectionError> {
    let mut output = String::new();
    output
        .try_reserve_exact(usize_decimal_length(value))
        .map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?;
    write!(output, "{value}").map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?;
    Ok(output)
}

fn usize_decimal_length(mut value: usize) -> usize {
    let mut length = 1;
    while value >= 10 {
        value /= 10;
        length += 1;
    }
    length
}

fn append_external_data_entry(
    tensor: &mut Vec<u8>,
    key: &str,
    value: &str,
) -> Result<(), OnnxInitializerProjectionError> {
    let mut entry = Vec::new();
    append_bytes_field(&mut entry, 1, key.as_bytes())?;
    append_bytes_field(&mut entry, 2, value.as_bytes())?;
    append_bytes_field(tensor, TENSOR_EXTERNAL_DATA_FIELD, &entry)
}

fn append(out: &mut Vec<u8>, bytes: &[u8]) -> Result<(), OnnxInitializerProjectionError> {
    out.try_reserve(bytes.len())
        .map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?;
    out.extend_from_slice(bytes);
    Ok(())
}

fn append_varint_field(
    out: &mut Vec<u8>,
    field_number: u64,
    value: u64,
) -> Result<(), OnnxInitializerProjectionError> {
    append_varint(out, field_number << 3)?;
    append_varint(out, value)
}

fn append_bytes_field(
    out: &mut Vec<u8>,
    field_number: u64,
    value: &[u8],
) -> Result<(), OnnxInitializerProjectionError> {
    append_varint(out, (field_number << 3) | 2)?;
    append_varint(
        out,
        u64::try_from(value.len())
            .map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?,
    )?;
    append(out, value)
}

fn append_length_field_with_key(
    out: &mut Vec<u8>,
    original_key: &[u8],
    value: &[u8],
) -> Result<(), OnnxInitializerProjectionError> {
    append(out, original_key)?;
    append_varint(
        out,
        u64::try_from(value.len())
            .map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?,
    )?;
    append(out, value)
}

fn append_varint(out: &mut Vec<u8>, mut value: u64) -> Result<(), OnnxInitializerProjectionError> {
    out.try_reserve(10)
        .map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?;
    while value >= 0x80 {
        out.push((value.to_le_bytes()[0] & 0x7f) | 0x80);
        value >>= 7;
    }
    out.push(value.to_le_bytes()[0]);
    Ok(())
}
