use std::str;

use super::{
    GRAPH_INITIALIZER_FIELD, MIN_PROJECTED_TENSOR_BYTES, MODEL_GRAPH_FIELD, ONNX_FLOAT_DATA_TYPE,
    OnnxInitializerProjectionError, TENSOR_DATA_LOCATION_FIELD, TENSOR_DATA_TYPE_FIELD,
    TENSOR_DIMENSION_FIELD, TENSOR_EXTERNAL_DATA_FIELD, TENSOR_NAME_FIELD, TENSOR_RAW_DATA_FIELD,
    TENSOR_SEGMENT_FIELD,
};
use crate::onnx_model_policy::{
    EmbeddedOnnxModelError, FieldValue, read_field_value, read_varint, validate_embedded_onnx_model,
};

pub(super) struct WireField<'a> {
    pub(super) number: u64,
    pub(super) wire_type: u8,
    pub(super) value: FieldValue<'a>,
    pub(super) key: &'a [u8],
    pub(super) encoded: &'a [u8],
}

pub(super) struct TensorScan<'a> {
    pub(super) field_index: usize,
    pub(super) name: TensorName<'a>,
    pub(super) data_type: Option<u64>,
    pub(super) dimensions: ScannedDimensions,
    pub(super) raw_data: Option<&'a [u8]>,
    pub(super) encoding: TensorEncoding,
    pub(super) selected_index: Option<usize>,
}

pub(super) struct TensorName<'a> {
    pub(super) effective: Option<&'a str>,
    pub(super) has_invalid_utf8: bool,
}

pub(super) struct ScannedDimensions {
    pub(super) values: Vec<i64>,
    pub(super) valid: bool,
}

#[derive(Default)]
pub(super) struct TensorEncoding {
    pub(super) segmented: bool,
    pub(super) has_typed_data: bool,
    pub(super) has_unsupported_known_wire: bool,
}

pub(super) struct GraphScan<'a> {
    pub(super) fields: Vec<WireField<'a>>,
    pub(super) tensors: Vec<TensorScan<'a>>,
}

impl TensorScan<'_> {
    fn could_be_large_float(&self) -> bool {
        self.data_type == Some(ONNX_FLOAT_DATA_TYPE)
            && self
                .raw_data
                .is_some_and(|raw_data| raw_data.len() >= MIN_PROJECTED_TENSOR_BYTES)
    }

    pub(super) fn is_candidate(&self) -> bool {
        self.could_be_large_float()
            && !self.encoding.segmented
            && !self.encoding.has_typed_data
            && !self.encoding.has_unsupported_known_wire
    }
}

pub(super) fn scan_model(
    input: &[u8],
) -> Result<(Vec<WireField<'_>>, Vec<GraphScan<'_>>), OnnxInitializerProjectionError> {
    validate_embedded_onnx_model(input).map_err(OnnxInitializerProjectionError::InvalidModel)?;
    let model_fields = scan_fields(input)?;
    let mut graphs = Vec::new();
    for field in &model_fields {
        if field.number == MODEL_GRAPH_FIELD && field.wire_type == 2 {
            let FieldValue::Bytes(graph_bytes) = &field.value else {
                return Err(OnnxInitializerProjectionError::InvalidModel(
                    EmbeddedOnnxModelError::InvalidProtobuf,
                ));
            };
            graphs
                .try_reserve(1)
                .map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?;
            graphs.push(scan_graph(graph_bytes)?);
        }
    }
    Ok((model_fields, graphs))
}

fn scan_graph(bytes: &[u8]) -> Result<GraphScan<'_>, OnnxInitializerProjectionError> {
    let fields = scan_fields(bytes)?;
    let mut tensors = Vec::new();
    for (field_index, field) in fields.iter().enumerate() {
        if field.number != GRAPH_INITIALIZER_FIELD || field.wire_type != 2 {
            continue;
        }
        let FieldValue::Bytes(tensor_bytes) = &field.value else {
            return Err(invalid_protobuf());
        };
        tensors
            .try_reserve(1)
            .map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?;
        tensors.push(scan_tensor(field_index, tensor_bytes)?);
    }
    Ok(GraphScan { fields, tensors })
}

fn scan_tensor(
    field_index: usize,
    bytes: &[u8],
) -> Result<TensorScan<'_>, OnnxInitializerProjectionError> {
    let fields = scan_fields(bytes)?;
    let mut name = TensorName {
        effective: Some(""),
        has_invalid_utf8: false,
    };
    let mut data_type = None;
    let mut dimensions = ScannedDimensions {
        values: Vec::new(),
        valid: true,
    };
    let mut raw_data = None;
    let mut encoding = TensorEncoding::default();

    for field in &fields {
        if tensor_field_wire_support(field.number, field.wire_type) == Some(false) {
            encoding.has_unsupported_known_wire = true;
            continue;
        }
        match (field.number, field.wire_type, &field.value) {
            (TENSOR_NAME_FIELD, 2, FieldValue::Bytes(value)) => {
                let Ok(value) = str::from_utf8(value) else {
                    name.effective = None;
                    name.has_invalid_utf8 = true;
                    continue;
                };
                name.effective = Some(value);
            }
            (TENSOR_DATA_TYPE_FIELD, 0, FieldValue::Varint(value)) => {
                data_type = Some(*value);
            }
            (TENSOR_DIMENSION_FIELD, 0, FieldValue::Varint(value)) => {
                append_dimension(*value, &mut dimensions)?;
            }
            (TENSOR_DIMENSION_FIELD, 2, FieldValue::Bytes(packed)) => {
                parse_packed_dimensions(packed, &mut dimensions)?;
            }
            (TENSOR_RAW_DATA_FIELD, 2, FieldValue::Bytes(value)) => raw_data = Some(*value),
            (TENSOR_SEGMENT_FIELD, 2, FieldValue::Bytes(_)) => encoding.segmented = true,
            (4, 2 | 5, _) | (5 | 7 | 11, 0 | 2, _) | (6, 2, _) | (10, 1 | 2, _) => {
                encoding.has_typed_data = true;
            }
            _ => {}
        }
    }

    Ok(TensorScan {
        field_index,
        name,
        data_type,
        dimensions,
        raw_data,
        encoding,
        selected_index: None,
    })
}

fn tensor_field_wire_support(field_number: u64, wire_type: u8) -> Option<bool> {
    let supported = match field_number {
        TENSOR_DIMENSION_FIELD => matches!(wire_type, 0 | 2),
        TENSOR_DATA_TYPE_FIELD => wire_type == 0,
        TENSOR_SEGMENT_FIELD => wire_type == 2,
        4 => matches!(wire_type, 2 | 5),
        5 | 7 | 11 => matches!(wire_type, 0 | 2),
        6 | TENSOR_NAME_FIELD | TENSOR_RAW_DATA_FIELD | TENSOR_EXTERNAL_DATA_FIELD => {
            wire_type == 2
        }
        10 => matches!(wire_type, 1 | 2),
        TENSOR_DATA_LOCATION_FIELD => wire_type == 0,
        _ => return None,
    };
    Some(supported)
}

fn append_dimension(
    value: u64,
    dimensions: &mut ScannedDimensions,
) -> Result<(), OnnxInitializerProjectionError> {
    if !dimensions.valid {
        return Ok(());
    }
    let Ok(value) = i64::try_from(value) else {
        dimensions.valid = false;
        return Ok(());
    };
    if value < 0 {
        dimensions.valid = false;
        return Ok(());
    }
    dimensions
        .values
        .try_reserve(1)
        .map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?;
    dimensions.values.push(value);
    Ok(())
}

fn parse_packed_dimensions(
    packed: &[u8],
    dimensions: &mut ScannedDimensions,
) -> Result<(), OnnxInitializerProjectionError> {
    let mut offset = 0;
    while offset < packed.len() {
        let value = read_varint(packed, &mut offset).map_err(map_wire_error)?;
        append_dimension(value, dimensions)?;
    }
    Ok(())
}

pub(super) fn validate_float_length(
    dimensions: &[i64],
    raw_length: usize,
) -> Result<(), OnnxInitializerProjectionError> {
    let mut element_count = 1_usize;
    for dimension in dimensions {
        let dimension = usize::try_from(*dimension)
            .map_err(|_| OnnxInitializerProjectionError::InvalidInitializer)?;
        element_count = element_count
            .checked_mul(dimension)
            .ok_or(OnnxInitializerProjectionError::InvalidInitializer)?;
    }
    let byte_count = element_count
        .checked_mul(std::mem::size_of::<f32>())
        .ok_or(OnnxInitializerProjectionError::InvalidInitializer)?;
    if byte_count != raw_length {
        return Err(OnnxInitializerProjectionError::InvalidInitializer);
    }
    Ok(())
}

pub(super) fn scan_fields(
    bytes: &[u8],
) -> Result<Vec<WireField<'_>>, OnnxInitializerProjectionError> {
    let mut fields = Vec::new();
    let mut offset = 0;
    while offset < bytes.len() {
        let start = offset;
        let key = read_varint(bytes, &mut offset).map_err(map_wire_error)?;
        let number = key >> 3;
        let wire_type = u8::try_from(key & 7).map_err(|_| invalid_protobuf())?;
        let key_bytes = bytes.get(start..offset).ok_or_else(invalid_protobuf)?;
        let value = read_field_value(bytes, &mut offset, wire_type).map_err(map_wire_error)?;
        let encoded = bytes.get(start..offset).ok_or_else(invalid_protobuf)?;
        fields
            .try_reserve(1)
            .map_err(|_| OnnxInitializerProjectionError::ResourceExhausted)?;
        fields.push(WireField {
            number,
            wire_type,
            value,
            key: key_bytes,
            encoded,
        });
    }
    Ok(fields)
}

fn map_wire_error(error: EmbeddedOnnxModelError) -> OnnxInitializerProjectionError {
    match error {
        EmbeddedOnnxModelError::ResourceExhausted => {
            OnnxInitializerProjectionError::ResourceExhausted
        }
        _ => OnnxInitializerProjectionError::InvalidProtobuf,
    }
}

pub(super) fn invalid_protobuf() -> OnnxInitializerProjectionError {
    OnnxInitializerProjectionError::InvalidProtobuf
}
