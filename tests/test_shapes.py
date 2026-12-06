import json
from datetime import UTC, datetime
from decimal import Decimal

import pyarrow as pa
import pytest
from botocore.model import ShapeResolver

from aws_worker.shapes import arrow_type, column, input_value, to_json


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("string", pa.string()),
        ("integer", pa.int64()),
        ("long", pa.int64()),
        ("boolean", pa.bool_()),
        ("double", pa.float64()),
        ("float", pa.float64()),
        ("blob", pa.binary()),
        ("timestamp", pa.timestamp("us", tz="UTC")),
    ],
)
def test_scalar_types(kind, expected):
    shape = ShapeResolver({"Value": {"type": kind}}).get_shape_by_name("Value")
    assert arrow_type(shape, {}) == expected


def test_recursive_shapes_and_service_local_cache():
    resolver = ShapeResolver(
        {
            "Text": {"type": "string"},
            "Node": {"type": "structure", "members": {"Name": {"shape": "Text"}, "Child": {"shape": "Node"}}},
            "Empty": {"type": "structure", "members": {}},
            "Document": {"type": "structure", "document": True, "members": {}},
        }
    )
    cache = {}
    shape = resolver.get_shape_by_name("Node")
    expected = pa.struct([("Name", pa.string()), ("Child", pa.string())])
    assert arrow_type(shape, cache) == expected
    assert arrow_type(shape, cache) == expected
    values = column([{"Name": "root", "Child": {"Name": "leaf"}}], expected).to_pylist()
    assert json.loads(values[0]["Child"]) == {"Name": "leaf"}
    for name in ("Empty", "Document"):
        assert arrow_type(resolver.get_shape_by_name(name), cache) == pa.string()


@pytest.mark.parametrize(
    ("values", "type", "expected"),
    [
        (["42", "invalid", None], pa.int64(), [42, None, None]),
        ([True, {"k": 1}, None], pa.string(), ["true", '{"k":1}', None]),
        (["true", "false"], pa.bool_(), [True, False]),
        ([{"a": {"nested": 1}}], pa.map_(pa.string(), pa.string()), [[("a", '{"nested":1}')]]),
        ([[{"x": 1}]], pa.list_(pa.string()), [['{"x":1}']]),
    ],
)
def test_response_coercion(values, type, expected):  # noqa: A002
    assert column(values, type).to_pylist() == expected


def test_json_special_values_and_structured_arguments():
    assert json.loads(
        to_json({"blob": b"abc", "number": Decimal("1.25"), "time": datetime(2026, 1, 1, tzinfo=UTC)})
    ) == {
        "blob": "YWJj",
        "number": 1.25,
        "time": "2026-01-01T00:00:00+00:00",
    }
    shape = ShapeResolver({"Object": {"type": "structure", "members": {}}}).get_shape_by_name("Object")
    assert input_value('{"Key":"value"}', shape) == {"Key": "value"}
    with pytest.raises(ValueError, match="expected JSON"):
        input_value("not json", shape)
