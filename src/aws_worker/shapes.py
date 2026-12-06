"""botocore shapes to Arrow types, and botocore values to Arrow-ready values.

DuckDB has no recursive types, and some AWS shapes are recursive or untyped. Those
become JSON text at the point where typing stops:

  - a shape that contains itself (``Expression`` inside ``Expression``),
  - a document type (free-form JSON),
  - a structure with no members.

Everything else maps structurally, with member names kept exactly as AWS spells them.
"""

from __future__ import annotations

import base64
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pyarrow as pa
from botocore.model import Shape

_SCALARS: dict[str, pa.DataType] = {
    "string": pa.string(),
    # AWS models declare 32-bit integers that some services overflow; 64 bits costs nothing.
    "integer": pa.int64(),
    "long": pa.int64(),
    "boolean": pa.bool_(),
    "timestamp": pa.timestamp("us", tz="UTC"),
    "blob": pa.binary(),
    "float": pa.float64(),
    "double": pa.float64(),
}


def arrow_type(shape: Shape, cache: dict[str, pa.DataType]) -> pa.DataType:
    """The Arrow type for a botocore shape.

    ``cache`` maps shape names to types and must be private to one service: shape
    names are only unique within a service model.
    """
    return _arrow_type(shape, (), set(), cache)


def _arrow_type(shape: Shape, stack: tuple[str, ...], cut: set[str], cache: dict[str, pa.DataType]) -> pa.DataType:
    """``cut`` collects the enclosing shapes a recursion was cut at.

    A type is cached only if nothing was cut at a shape outside it: otherwise the
    same shape nested elsewhere could legitimately be typed deeper.
    """
    kind = shape.type_name
    if kind in _SCALARS:
        return _SCALARS[kind]
    if kind not in ("list", "map", "structure"):
        return pa.string()
    cached = cache.get(shape.name)
    if cached is not None:
        return cached
    if shape.name in stack:
        cut.add(shape.name)
        return pa.string()

    inner: set[str] = set()
    nested = (*stack, shape.name)
    result: pa.DataType
    if kind == "list":
        result = pa.list_(_arrow_type(shape.member, nested, inner, cache))
    elif kind == "map":
        result = pa.map_(pa.string(), _arrow_type(shape.value, nested, inner, cache))
    elif getattr(shape, "is_document_type", False) or not shape.members:
        result = pa.string()
    else:
        result = pa.struct([pa.field(n, _arrow_type(m, nested, inner, cache)) for n, m in shape.members.items()])
    inner.discard(shape.name)
    if not inner:
        cache[shape.name] = result
    cut |= inner
    return result


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, Decimal):
        return float(value)
    return str(value)


def to_json(value: Any) -> str:
    """JSON text for a value typing stopped at. Timestamps are ISO 8601, blobs base64."""
    return json.dumps(value, separators=(",", ":"), default=_json_default)


def coerce(value: Any, type: pa.DataType) -> Any:  # noqa: A002 - mirrors pyarrow
    """Make a botocore response value acceptable to pyarrow for ``type``.

    Only used after pyarrow rejected a column as-is, which is the normal case for a
    column typed as JSON text and otherwise means the service strayed from its model.
    """
    if value is None:
        return None
    if pa.types.is_string(type):
        if isinstance(value, str):
            return value
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (dict, list, tuple)):
            return to_json(value)
        if isinstance(value, (bytes, bytearray)):
            return bytes(value).decode("utf-8", "replace")
        return _json_default(value) if isinstance(value, (datetime, date)) else str(value)
    if pa.types.is_struct(type):
        if not isinstance(value, dict):
            return None
        return {f.name: coerce(value.get(f.name), f.type) for f in type}
    if pa.types.is_list(type):
        if not isinstance(value, (list, tuple)):
            return None
        return [coerce(v, type.value_type) for v in value]
    if pa.types.is_map(type):
        if not isinstance(value, dict):
            return None
        return [(str(k), coerce(v, type.item_type)) for k, v in value.items()]
    if pa.types.is_integer(type):
        try:
            return int(value)
        except TypeError, ValueError:
            return None
    if pa.types.is_floating(type):
        try:
            return float(value)
        except TypeError, ValueError:
            return None
    if pa.types.is_boolean(type):
        return value.lower() == "true" if isinstance(value, str) else bool(value)
    if pa.types.is_timestamp(type):
        if isinstance(value, datetime):
            return value
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value).astimezone()
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if pa.types.is_binary(type):
        return value.encode("utf-8") if isinstance(value, str) else bytes(value)
    return value


def column(values: list[Any], type: pa.DataType) -> pa.Array[Any]:  # noqa: A002 - mirrors pyarrow
    """An Arrow array of ``type`` from botocore response values."""
    try:
        return pa.array(values, type=type)
    except pa.ArrowInvalid, pa.ArrowTypeError, pa.ArrowNotImplementedError, TypeError, ValueError:
        return pa.array([coerce(v, type) for v in values], type=type)


def input_value(value: Any, shape: Shape) -> Any:
    """A SQL argument as the value botocore expects for an input member.

    Lists, maps and structures are passed as JSON text; blobs as text.
    """
    kind = shape.type_name
    if kind in ("list", "map", "structure"):
        if not isinstance(value, str):
            return value
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{shape.name}: expected JSON for a {kind} argument: {exc}") from exc
    if kind == "blob" and isinstance(value, str):
        return value.encode("utf-8")
    return value
