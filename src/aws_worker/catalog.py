"""Assemble the operations into the ``aws`` catalog: one schema per AWS service.

Every operation is a function, ``aws.<service>.<operation>``. One with no required
input is also a table of the same name, so ``SELECT * FROM aws.ec2.describe_vpcs``
and ``aws.ec2.describe_vpcs(region := 'eu-west-1')`` are the same scan.

Per-operation discovery metadata (``meta.object_tags``) is generated when DuckDB
first lists a schema, not at startup: building it for all ~8,000 operations up front
would add seconds to every worker launch.
"""

from __future__ import annotations

import dataclasses
import gc
import json
import os
import threading
from collections.abc import Iterable, Sequence
from dataclasses import replace
from typing import Any, cast

from vgi.catalog import Catalog, ReadOnlyCatalogInterface, Schema, Table
from vgi.catalog.catalog_interface import (
    AttachOpaqueData,
    CatalogAttachResult,
    CatalogExample,
    FunctionInfo,
    SchemaObjectType,
    SerializedSchema,
    TableInfo,
)

from . import meta
from .operations import Operation, load_operations
from .options import ATTACH_OPTION_SPECS, AttachOptions
from .runtime import make_function

CATALOG_NAME = meta.CATALOG_NAME
SOURCE_URL = meta.SOURCE_URL
DEFAULT_SCHEMA = "sts"  # schema used for unqualified names
CATALOG_COMMENT = meta.CATALOG_COMMENT

#: Comma-separated botocore service names: build the catalog for only these (development).
SERVICES_ENV = "VGI_AWS_SERVICES"


def build_catalog(operations: Iterable[Operation]) -> Catalog:
    """The catalog for ``operations``: one schema per service."""
    ops = list(operations)
    # ``description`` is a cached_property: setting the cached value replaces it.
    for op in ops:
        better = meta.substantive_description(op)
        if better is not None:
            op.__dict__["description"] = better
    by_qualified = {op.qualified: op for op in ops}
    for qualified, description in meta.unique_descriptions(ops).items():
        by_qualified[qualified].__dict__["description"] = description
    by_schema: dict[str, list[Operation]] = {}
    for op in ops:
        by_schema.setdefault(op.schema, []).append(op)
    schemas = []
    for name in sorted(by_schema):
        schema_ops = by_schema[name]
        functions: list[Any] = []
        tables: list[Table] = []
        for op in schema_ops:
            fn = make_function(op)
            functions.append(fn)
            if not op.required_arguments:
                tables.append(Table(name=op.name, function=cast(Any, fn), comment=op.description))
        schemas.append(
            Schema(
                path=[name],
                functions=functions,
                tables=tables,
                comment=meta.schema_comment(schema_ops),
                tags=meta.schema_tags(schema_ops),
            )
        )
    default = DEFAULT_SCHEMA if DEFAULT_SCHEMA in by_schema else schemas[0].path[0]
    return Catalog(
        name=CATALOG_NAME,
        default_schema=default,
        schemas=schemas,
        comment=CATALOG_COMMENT,
        source_url=SOURCE_URL,
        tags=meta.CATALOG_TAGS,
    )


def _selected_services() -> set[str] | None:
    names = {s.strip() for s in os.environ.get(SERVICES_ENV, "").split(",") if s.strip()}
    return names or None


def _build() -> Catalog:
    # Building ~8,000 classes allocates millions of long-lived objects; collecting
    # mid-build only re-walks them. Do not freeze the process-wide heap afterwards:
    # freezing Haybarn's extension objects crashes interpreter shutdown on Python 3.14.
    gc.disable()
    try:
        return build_catalog(load_operations(services=_selected_services()))
    finally:
        gc.enable()


AWS_CATALOG = _build()


class _ObjectMetadata:
    """Per-operation tags, built per schema on first use and then shared."""

    def __init__(self, catalog: Catalog) -> None:
        self._ops: dict[str, dict[str, Operation]] = {}
        for schema in catalog.schemas:
            ops = [cast(Operation, getattr(fn, "OPERATION")) for fn in schema.functions]  # noqa: B009
            self._ops[schema.path[0].lower()] = {op.name: op for op in ops}
        self._tags: dict[str, dict[str, dict[str, str]]] = {}
        self._lock = threading.Lock()

    def operation(self, schema: str, name: str) -> Operation | None:
        return self._ops.get(schema.lower(), {}).get(name)

    def tags(self, schema: str, name: str) -> dict[str, str]:
        key = schema.lower()
        cached = self._tags.get(key)
        if cached is None:
            ops: Sequence[Operation] = list(self._ops.get(key, {}).values())
            sources = meta.lateral_sources(ops)
            built = {op.name: meta.object_tags(op, sources.get(op.name)) for op in ops}
            with self._lock:
                cached = self._tags.setdefault(key, built)
        return cached.get(name, {})


class AwsCatalog(ReadOnlyCatalogInterface):
    """The catalog's ATTACH, and the per-operation metadata in its listings."""

    catalog = AWS_CATALOG
    catalog_name = CATALOG_NAME
    attach_option_specs = ATTACH_OPTION_SPECS
    _metadata = _ObjectMetadata(AWS_CATALOG)

    def catalog_attach(self, *, name: str, options: dict[str, Any], **kwargs: Any) -> CatalogAttachResult:
        """Validate the ATTACH options and carry them to every call in the attachment."""
        result = super().catalog_attach(name=name, options=options, **kwargs)
        payload = AttachOptions.from_attach(options).to_bytes()
        return replace(result, attach_opaque_data=AttachOpaqueData(payload), attach_opaque_data_required=True)

    def _function_to_info(self, func_cls: type, schema_path: Any) -> FunctionInfo:
        info = super()._function_to_info(func_cls, schema_path)
        tags = self._metadata.tags(str(schema_path[0]), info.name)
        if not tags:
            return info
        examples = [CatalogExample(sql=e["sql"], description=e["description"]) for e in meta_examples(tags)]
        return dataclasses.replace(info, tags={**info.tags, **tags}, examples=examples)

    def schema_contents(self, *, path: Any, type: Any, **kwargs: Any) -> Any:  # noqa: A002 - SDK keyword
        """List a schema's objects, adding per-operation tags and column comments to tables."""
        results = super().schema_contents(path=path, type=type, **kwargs)
        kind = type if isinstance(type, SchemaObjectType) else SchemaObjectType(type)
        if kind != SchemaObjectType.TABLE:
            return results
        out = []
        for info in results:
            op = self._metadata.operation(str(path[0]), info.name) if isinstance(info, TableInfo) else None
            if op is None:
                out.append(info)
                continue
            tags = {
                k: v
                for k, v in self._metadata.tags(str(path[0]), info.name).items()
                if k != "vgi.result_columns_schema"
            }
            columns = SerializedSchema(meta.commented_schema(op).serialize().to_pybytes())
            out.append(dataclasses.replace(info, tags={**info.tags, **tags}, columns=columns))
        return out


def meta_examples(tags: dict[str, str]) -> list[dict[str, str]]:
    """The example queries stored in an object's tags."""
    return list(json.loads(tags.get("vgi.example_queries", "[]")))
