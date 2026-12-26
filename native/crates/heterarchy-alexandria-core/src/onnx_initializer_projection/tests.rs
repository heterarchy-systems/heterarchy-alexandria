use super::wire::scan_fields;
use super::{
    GRAPH_INITIALIZER_FIELD, InitializerRegistration, MODEL_GRAPH_FIELD, ModelProjection,
    OnnxInitializerProjectionError, TENSOR_DATA_LOCATION_FIELD, TENSOR_EXTERNAL_DATA_FIELD,
    TENSOR_RAW_DATA_FIELD, project_embedded_float_initializers,
};
use crate::onnx_model_policy::{FieldValue, validate_embedded_onnx_model};

fn put_varint(mut value: u64, output: &mut Vec<u8>) {
    while value >= 0x80 {
        output.push((value.to_le_bytes()[0] & 0x7f) | 0x80);
        value >>= 7;
    }
    output.push(value.to_le_bytes()[0]);
}

fn varint_field(number: u64, value: u64) -> Vec<u8> {
    let mut output = Vec::new();
    put_varint(number << 3, &mut output);
    put_varint(value, &mut output);
    output
}

fn bytes_field(number: u64, value: &[u8]) -> Vec<u8> {
    let mut output = Vec::new();
    put_varint((number << 3) | 2, &mut output);
    let Ok(length) = u64::try_from(value.len()) else {
        return output;
    };
    put_varint(length, &mut output);
    output.extend_from_slice(value);
    output
}

fn packed_i64_field(number: u64, values: &[u64]) -> Vec<u8> {
    let mut packed = Vec::new();
    for value in values {
        put_varint(*value, &mut packed);
    }
    bytes_field(number, &packed)
}

fn tensor(name: &[u8], dimensions: &[i64], data_type: u64, raw_data: &[u8]) -> Vec<u8> {
    let mut bytes = Vec::new();
    for dimension in dimensions {
        let mut field = Vec::new();
        put_varint(1 << 3, &mut field);
        let Ok(encoded_dimension) = u64::try_from(*dimension) else {
            return bytes;
        };
        put_varint(encoded_dimension, &mut field);
        bytes.extend_from_slice(&field);
    }
    bytes.extend_from_slice(&varint_field(2, data_type));
    bytes.extend_from_slice(&bytes_field(8, name));
    bytes.extend_from_slice(&bytes_field(9, raw_data));
    bytes
}

fn model(graphs: &[Vec<u8>]) -> Vec<u8> {
    let mut bytes = Vec::new();
    bytes.extend_from_slice(&varint_field(1, 13));
    for graph in graphs {
        bytes.extend_from_slice(&bytes_field(7, graph));
    }
    bytes
}

fn graph(initializers: &[Vec<u8>]) -> Vec<u8> {
    let mut bytes = Vec::new();
    for initializer in initializers {
        bytes.extend_from_slice(&bytes_field(5, initializer));
    }
    bytes
}

fn projection(bytes: &[u8]) -> Result<Option<ModelProjection<'_>>, OnnxInitializerProjectionError> {
    project_embedded_float_initializers(bytes)
}

fn encoded_field(bytes: &[u8], number: u64) -> Option<&[u8]> {
    scan_fields(bytes)
        .ok()?
        .into_iter()
        .find(|field| field.number == number)
        .map(|field| field.encoded)
}

fn message_field(bytes: &[u8], number: u64) -> Option<&[u8]> {
    scan_fields(bytes)
        .ok()?
        .into_iter()
        .find(|field| field.number == number)
        .and_then(|field| match field.value {
            FieldValue::Bytes(value) => Some(value),
            FieldValue::Varint(_) | FieldValue::Other => None,
        })
}

fn graph_initializer_at(
    model_bytes: &[u8],
    graph_index: usize,
    initializer_index: usize,
) -> Option<&[u8]> {
    let model_fields = scan_fields(model_bytes).ok()?;
    let graph_bytes = model_fields
        .iter()
        .filter_map(|field| match &field.value {
            FieldValue::Bytes(graph) if field.number == 7 => Some(*graph),
            FieldValue::Bytes(_) | FieldValue::Varint(_) | FieldValue::Other => None,
        })
        .nth(graph_index)?;
    let graph_fields = scan_fields(graph_bytes).ok()?;
    graph_fields
        .iter()
        .filter_map(|field| match &field.value {
            FieldValue::Bytes(initializer) if field.number == GRAPH_INITIALIZER_FIELD => {
                Some(*initializer)
            }
            FieldValue::Bytes(_) | FieldValue::Varint(_) | FieldValue::Other => None,
        })
        .nth(initializer_index)
}

fn projection_preserves_unknown_fields(source: &[u8], projected: &[u8]) -> Option<bool> {
    let source_tensor = message_field(message_field(source, 7)?, 5)?;
    let projected_tensor = message_field(message_field(projected, 7)?, 5)?;
    Some(
        encoded_field(source, 120) == encoded_field(projected, 120)
            && encoded_field(source_tensor, 100) == encoded_field(projected_tensor, 100),
    )
}

fn projection_has_expected_external_initializer(projected: &[u8]) -> Option<bool> {
    let model_fields = scan_fields(projected).ok()?;
    let mut found = false;
    for graph in model_fields.iter().filter_map(|field| match &field.value {
        FieldValue::Bytes(graph) if field.number == MODEL_GRAPH_FIELD => Some(*graph),
        FieldValue::Bytes(_) | FieldValue::Varint(_) | FieldValue::Other => None,
    }) {
        let graph_fields = scan_fields(graph).ok()?;
        for tensor in graph_fields.iter().filter_map(|field| match &field.value {
            FieldValue::Bytes(tensor) if field.number == GRAPH_INITIALIZER_FIELD => Some(*tensor),
            FieldValue::Bytes(_) | FieldValue::Varint(_) | FieldValue::Other => None,
        }) {
            let fields = scan_fields(tensor).ok()?;
            if fields
                .iter()
                .any(|field| field.number == TENSOR_EXTERNAL_DATA_FIELD)
            {
                found = true;
                if fields
                    .iter()
                    .any(|field| field.number == TENSOR_RAW_DATA_FIELD && field.wire_type == 2)
                    || !fields.iter().any(|field| {
                        field.number == TENSOR_DATA_LOCATION_FIELD
                            && matches!(field.value, FieldValue::Varint(1))
                    })
                {
                    return Some(false);
                }
            }
        }
    }
    Some(found)
}

#[test]
fn projects_large_float_payload_and_preserves_untouched_model_fields() {
    let mut raw = vec![0_u8; 128];
    raw[0..4].copy_from_slice(&(-0.0_f32).to_le_bytes());
    raw[4..8].copy_from_slice(&f32::from_bits(0x7fc1_2345).to_le_bytes());
    let mut tensor = tensor(b"weights", &[32], 1, &raw);
    tensor.extend_from_slice(&bytes_field(100, b"unknown-tensor-field"));
    let graph = graph(&[tensor]);
    let mut source = model(&[graph]);
    source.extend_from_slice(&bytes_field(120, b"unknown-model-field"));

    let Ok(Some(projection)) = projection(&source) else {
        unreachable!("large unambiguous FLOAT tensor must project");
    };
    assert_eq!(projection.initializers().len(), 1);
    assert_eq!(projection.initializers()[0].name(), "weights");
    assert_eq!(projection.initializers()[0].dimensions(), [32]);
    assert_eq!(projection.initializers()[0].raw_data(), raw.as_slice());
    if let Err(error) = projection.validate_registrations([InitializerRegistration {
        name: "weights",
        dimensions: &[32],
        data_type: 1,
    }]) {
        unreachable!("matching SDK-owned initializer must pass: {error}");
    }

    let projected = projection.into_model_bytes();
    if let Err(error) = validate_embedded_onnx_model(&source) {
        unreachable!("original embedded-resource model must pass unchanged policy: {error}");
    }
    assert_eq!(
        projection_has_expected_external_initializer(&projected),
        Some(true)
    );
    assert_eq!(
        projection_preserves_unknown_fields(&source, &projected),
        Some(true)
    );
}

#[test]
fn protobuf_last_singular_values_and_packed_dimensions_are_used() {
    let mut raw = vec![0_u8; 128];
    raw[0..4].copy_from_slice(&(-0.0_f32).to_le_bytes());
    raw[4..8].copy_from_slice(&f32::from_bits(0x7fc0_1234).to_le_bytes());
    let mut fields = Vec::new();
    fields.extend_from_slice(&varint_field(1, 4));
    fields.extend_from_slice(&varint_field(2, 7));
    fields.extend_from_slice(&varint_field(2, 1));
    fields.extend_from_slice(&bytes_field(8, b"old-name"));
    fields.extend_from_slice(&bytes_field(8, b"last-name"));
    fields.extend_from_slice(&bytes_field(9, &[1, 2, 3, 4]));
    fields.extend_from_slice(&packed_i64_field(1, &[8]));
    fields.extend_from_slice(&bytes_field(9, &raw));
    let onnx_tensor = fields;
    let source = model(&[graph(&[onnx_tensor])]);

    let Ok(Some(projection)) = projection(&source) else {
        unreachable!("effective FLOAT tensor must project");
    };
    let initializer = &projection.initializers()[0];
    assert_eq!(initializer.name(), "last-name");
    assert_eq!(initializer.dimensions(), [4, 8]);
    assert_eq!(initializer.raw_data(), raw.as_slice());
}

#[test]
fn duplicate_names_include_ineligible_tensors_and_graph_fragments() {
    let large = tensor(b"duplicate", &[32], 1, &[0_u8; 128]);
    let small = tensor(b"duplicate", &[1], 1, &[0_u8; 4]);
    let source = model(&[graph(&[large]), graph(&[small])]);
    assert_eq!(
        projection(&source).err(),
        Some(OnnxInitializerProjectionError::AmbiguousInitializerName)
    );

    let float_duplicate = tensor(b"duplicate", &[32], 1, &[0_u8; 128]);
    let non_float_duplicate = tensor(b"duplicate", &[32], 7, &[0_u8; 128]);
    let source = model(&[graph(&[float_duplicate, non_float_duplicate])]);
    assert_eq!(
        projection(&source).err(),
        Some(OnnxInitializerProjectionError::AmbiguousInitializerName)
    );
}

#[test]
fn unsupported_known_wire_encoding_stays_embedded_when_another_graph_projects() {
    let mut malformed = tensor(b"malformed-wire-data", &[32], 1, &[0_u8; 128]);
    // Varint wire form for bytes field Tensor.raw_data must keep the tensor embedded.
    malformed.extend_from_slice(&varint_field(TENSOR_RAW_DATA_FIELD, 128));
    let source = model(&[
        graph(&[malformed]),
        graph(&[tensor(b"valid", &[32], 1, &[0_u8; 128])]),
    ]);

    let Ok(Some(projected)) = projection(&source) else {
        unreachable!("the valid FLOAT tensor in the second graph must project");
    };
    assert_eq!(projected.initializers().len(), 1);
    assert_eq!(projected.initializers()[0].name(), "valid");
    let projected_bytes = projected.into_model_bytes();
    assert_eq!(
        graph_initializer_at(&source, 0, 0),
        graph_initializer_at(&projected_bytes, 0, 0),
        "the ineligible tensor must retain its exact original encoding"
    );
    assert!(projection_has_expected_external_initializer(&projected_bytes).unwrap_or(false));
}

#[test]
fn unsupported_mixed_segmented_and_small_initializers_remain_embedded() {
    let small = tensor(b"small", &[1], 1, &[0_u8; 4]);
    let non_float = tensor(b"int64", &[16], 7, &[0_u8; 128]);
    let mut mixed = tensor(b"mixed", &[32], 1, &[0_u8; 128]);
    mixed.extend_from_slice(&bytes_field(4, &[0, 0, 0, 0]));
    let mut segmented = tensor(b"segmented", &[32], 1, &[0_u8; 128]);
    let mut segment = varint_field(1, 0);
    segment.extend_from_slice(&varint_field(2, 32));
    segmented.extend_from_slice(&bytes_field(3, &segment));
    let source = model(&[graph(&[small, non_float, mixed, segmented])]);
    let Ok(None) = projection(&source) else {
        unreachable!("unsupported layouts stay embedded");
    };
}

#[test]
fn malformed_shape_and_unresolved_names_fail_only_when_projecting() {
    let malformed_shape = tensor(b"bad-shape", &[127], 1, &[0_u8; 128]);
    let source = model(&[graph(&[malformed_shape])]);
    assert_eq!(
        projection(&source).err(),
        Some(OnnxInitializerProjectionError::InvalidInitializer)
    );

    let mut negative_dimension = tensor(b"negative", &[32], 1, &[0_u8; 128]);
    let negative_field = varint_field(1, u64::MAX);
    negative_dimension.splice(0..0, negative_field);
    let source = model(&[graph(&[negative_dimension])]);
    assert_eq!(
        projection(&source).err(),
        Some(OnnxInitializerProjectionError::InvalidInitializer)
    );

    let invalid_name = tensor(&[0xff], &[32], 1, &[0_u8; 128]);
    let projected_elsewhere = tensor(b"valid", &[32], 1, &[0_u8; 128]);
    let source = model(&[graph(&[invalid_name, projected_elsewhere])]);
    assert_eq!(
        projection(&source).err(),
        Some(OnnxInitializerProjectionError::AmbiguousInitializerName)
    );

    let nul_name = tensor(b"valid\0name", &[32], 1, &[0_u8; 128]);
    assert_eq!(
        projection(&model(&[graph(&[nul_name])])).err(),
        Some(OnnxInitializerProjectionError::AmbiguousInitializerName)
    );

    let scalar = tensor(b"scalar", &[], 1, &[0_u8; 128]);
    assert_eq!(
        projection(&model(&[graph(&[scalar])])).err(),
        Some(OnnxInitializerProjectionError::InvalidInitializer)
    );
}

#[test]
fn original_external_data_gate_runs_before_projection() {
    let mut external = tensor(b"external", &[32], 1, &[0_u8; 128]);
    external.extend_from_slice(&bytes_field(13, b"original external reference"));
    let source = model(&[graph(&[external])]);
    let Err(error) = projection(&source) else {
        unreachable!("original external data remains rejected");
    };
    assert_eq!(
        error,
        OnnxInitializerProjectionError::InvalidModel(
            crate::onnx_model_policy::EmbeddedOnnxModelError::ExternalTensorData
        )
    );
}

#[test]
fn registration_count_name_dimensions_and_type_must_all_match() {
    let source = model(&[graph(&[tensor(b"weights", &[32], 1, &[0_u8; 128])])]);
    let Ok(Some(projection)) = projection(&source) else {
        unreachable!("large FLOAT source is valid and projected");
    };
    for actual in [
        vec![],
        vec![InitializerRegistration {
            name: "wrong",
            dimensions: &[32],
            data_type: 1,
        }],
        vec![InitializerRegistration {
            name: "weights",
            dimensions: &[4, 8],
            data_type: 1,
        }],
        vec![InitializerRegistration {
            name: "weights",
            dimensions: &[32],
            data_type: 7,
        }],
        {
            let registration = InitializerRegistration {
                name: "weights",
                dimensions: &[32],
                data_type: 1,
            };
            vec![registration, registration]
        },
    ] {
        assert_eq!(
            projection.validate_registrations(actual),
            Err(OnnxInitializerProjectionError::RegistrationMismatch)
        );
    }
}
