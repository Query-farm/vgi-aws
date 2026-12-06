"""The exposed AWS operations: the manifest joined with botocore's service models.

``manifest.json`` (see ``tools/generate_manifest.py``) says which operations exist
and how each one pages and yields rows. Types come from botocore, so the two must
be the same version.
"""

from __future__ import annotations

import json
import keyword
import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

import botocore
import botocore.session
import pyarrow as pa
from botocore.model import OperationModel, ServiceModel, Shape

from .shapes import arrow_type

MANIFEST_PATH = Path(__file__).parent / "manifest.json"

#: The column every result carries: the region the row came from.
REGION_COLUMN = "_aws_region"
#: The region label of a service with one endpoint per partition (IAM, Route 53, ...).
GLOBAL_REGION = "aws-global"

#: Named arguments every function takes. An AWS input member that collides with one
#: (case-insensitively, as DuckDB matches argument names) gets a trailing underscore.
COMMON_ARGS = ("region", "region_errors", "cache_ttl")

#: DuckDB reserved words (``duckdb_keywords()``), unusable as bare argument names.
SQL_RESERVED = frozenset(
    (  # noqa: SIM905 - one word list, wrapped
        "all analyse analyze and any array as asc asymmetric both case cast check collate column "
        "constraint create default deferrable desc describe distinct do else end except false fetch for "
        "foreign from group having in initially intersect into lambda lateral leading limit not null "
        "offset on only or order pivot pivot_longer pivot_wider placing primary qualify references "
        "returning select show some summarize symmetric table then to trailing true union unique unpivot "
        "using variadic when where window with"
    ).split()
)

_TAGS = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


def plain_text(doc: str | None, limit: int = 400) -> str:
    """AWS documentation (HTML) as one line of text, cut at a sentence when it can be."""
    text = _SPACE.sub(" ", _TAGS.sub(" ", doc or "")).strip()
    if len(text) <= limit:
        return text
    cut = text.rfind(". ", 0, limit)
    return text[: cut + 1] if cut > limit // 3 else text[:limit].rstrip() + "…"


@dataclass(frozen=True, slots=True)
class Argument:
    """One SQL argument of an operation, bound to an AWS input member."""

    name: str  # the SQL argument name
    member: str  # the AWS input member name
    shape: Shape
    required: bool
    doc: str

    @property
    def python_type(self) -> type:
        """The Python type of the SQL argument; anything structured travels as JSON text."""
        kind = self.shape.type_name
        if kind in ("integer", "long"):
            return int
        if kind == "boolean":
            return bool
        if kind in ("float", "double"):
            return float
        return str

    @property
    def constraints(self) -> dict[str, Any]:
        """Machine-readable limits from the model: an enum's values, a number's bounds."""
        kind = self.shape.type_name
        values = tuple(dict.fromkeys(str(v) for v in getattr(self.shape, "enum", None) or ()))
        if kind == "string" and len(values) > 1:
            return {"choices": values}
        if kind in ("integer", "long"):
            meta = self.shape.metadata
            bounds = {k: int(meta[m]) for k, m in (("ge", "min"), ("le", "max")) if m in meta}
            return bounds
        return {}

    @property
    def arrow_type(self) -> pa.DataType:
        """The Arrow type of the SQL argument."""
        types: dict[type, pa.DataType] = {int: pa.int64(), bool: pa.bool_(), float: pa.float64()}
        return types.get(self.python_type, pa.string())


@dataclass(frozen=True)
class Operation:
    """One read-only AWS API operation, exposed as one SQL function."""

    service: str  # botocore service name: "ec2", "resource-groups"
    schema: str  # SQL schema: "ec2", "resource_groups"
    op_name: str  # "DescribeInstances"
    name: str  # SQL name: "describe_instances"
    is_global: bool
    once: bool  # account-wide answer from any region: never fanned out
    rows: tuple[str, ...]  # path to the list of row structures; empty = one row per response
    in_tokens: tuple[str, ...]
    out_tokens: tuple[str, ...]
    more_results: str | None
    hidden: frozenset[str]
    sensitive: bool
    model: OperationModel
    _types: dict[str, pa.DataType]

    @property
    def qualified(self) -> str:
        """``service.OperationName``, unique across the catalog."""
        return f"{self.service}.{self.op_name}"

    @cached_property
    def description(self) -> str:
        """The operation's AWS documentation as one line of text."""
        return plain_text(self.model.documentation) or f"AWS {self.service} {self.op_name}."

    @cached_property
    def row_shape(self) -> Shape | None:
        """The structure whose members are the result columns."""
        shape = self.model.output_shape
        if shape is None:
            return None
        for part in self.rows:
            shape = shape.members[part]
        return shape.member if self.rows else shape

    @cached_property
    def output_schema(self) -> pa.Schema:
        """The result columns: ``_aws_region`` and the row shape's members."""
        fields: list[pa.Field[Any]] = [pa.field(REGION_COLUMN, pa.string(), nullable=False)]
        shape = self.row_shape
        if shape is not None:
            # A page of a paged response is a row; its cursor is plumbing, not data.
            skip = set() if self.rows else {t for t in self.out_tokens if t in shape.members}
            fields += [
                pa.field(name, arrow_type(member, self._types))
                for name, member in shape.members.items()
                if name not in skip and name != REGION_COLUMN
            ]
        return pa.schema(fields)

    @cached_property
    def arguments(self) -> tuple[Argument, ...]:
        """Required input members first (positional, in model order), then optional ones (named)."""
        shape = self.model.input_shape
        if shape is None:
            return ()
        required = [m for m in shape.required_members if m in shape.members]
        optional = [m for m in shape.members if m not in required and m not in self.hidden]
        taken = {c.lower() for c in COMMON_ARGS}
        out = []
        for member in [*required, *optional]:
            name = re.sub(r"\W", "_", member)
            if name[0].isdigit():
                name = "_" + name
            while keyword.iskeyword(name) or name.lower() in SQL_RESERVED or name.lower() in taken:
                name += "_"
            taken.add(name.lower())
            member_shape = shape.members[member]
            out.append(
                Argument(
                    name=name,
                    member=member,
                    shape=member_shape,
                    required=member in required,
                    doc=plain_text(member_shape.documentation, 200) or f"The {member} request parameter.",
                )
            )
        return tuple(out)

    @property
    def required_arguments(self) -> tuple[Argument, ...]:
        """The positional, per-row arguments."""
        return tuple(a for a in self.arguments if a.required)

    @property
    def optional_arguments(self) -> tuple[Argument, ...]:
        """The named arguments."""
        return tuple(a for a in self.arguments if not a.required)


class ManifestError(RuntimeError):
    """The committed manifest does not match the installed botocore."""


def load_manifest(path: Path = MANIFEST_PATH) -> dict[str, Any]:
    """The committed manifest, checked against the installed botocore."""
    manifest: dict[str, Any] = json.loads(path.read_text())
    if manifest["botocore"] != botocore.__version__:
        raise ManifestError(
            f"aws_worker/manifest.json was generated from botocore {manifest['botocore']} but botocore "
            f"{botocore.__version__} is installed. Install the pinned version, or run `make codegen`."
        )
    return manifest


def load_operations(manifest: dict[str, Any] | None = None, *, services: set[str] | None = None) -> Iterator[Operation]:
    """Every exposed operation, in manifest order. ``services`` limits which are loaded."""
    manifest = manifest if manifest is not None else load_manifest()
    session = botocore.session.get_session()
    for service, entry in manifest["services"].items():
        if services is not None and service not in services:
            continue
        model: ServiceModel = session.get_service_model(service)
        types: dict[str, pa.DataType] = {}
        for op_name, op in entry["operations"].items():
            yield Operation(
                service=service,
                schema=entry["schema"],
                op_name=op_name,
                name=op["name"],
                is_global=bool(entry.get("global")),
                once=bool(op.get("once")),
                rows=tuple(op["rows"].split(".")) if op.get("rows") else (),
                in_tokens=tuple(op.get("in", ())),
                out_tokens=tuple(op.get("out", ())),
                more_results=op.get("more"),
                hidden=frozenset(op.get("hide", ())),
                sensitive=bool(op.get("sensitive")),
                model=model.operation_model(op_name),
                _types=types,
            )
