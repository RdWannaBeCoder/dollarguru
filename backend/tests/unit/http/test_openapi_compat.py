from dollarguru.entrypoints.http.openapi_compat import nullable_as_type_arrays


def test_nullable_scalar_becomes_type_array_keeping_constraints() -> None:
    schema = {
        "anyOf": [{"type": "string", "maxLength": 9}, {"type": "null"}],
        "title": "Since",
    }
    assert nullable_as_type_arrays(schema) == {
        "type": ["string", "null"],
        "maxLength": 9,
        "title": "Since",
    }


def test_nullable_ref_drops_null_branch() -> None:
    schema = {"anyOf": [{"$ref": "#/components/schemas/MeOut"}, {"type": "null"}]}
    assert nullable_as_type_arrays(schema) == {"anyOf": [{"$ref": "#/components/schemas/MeOut"}]}


def test_other_unions_and_nested_nodes() -> None:
    doc = {
        "a": [{"anyOf": [{"type": "string"}, {"type": "integer"}]}],
        "b": {"properties": {"x": {"anyOf": [{"type": "boolean"}, {"type": "null"}]}}},
    }
    assert nullable_as_type_arrays(doc) == {
        "a": [{"anyOf": [{"type": "string"}, {"type": "integer"}]}],
        "b": {"properties": {"x": {"type": ["boolean", "null"]}}},
    }
