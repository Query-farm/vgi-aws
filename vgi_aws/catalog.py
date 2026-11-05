"""Assemble the operations into the ``aws`` catalog: one schema per AWS service.

Every operation is a function, ``aws.<service>.<operation>``. One with no required
input is also a table of the same name, so ``SELECT * FROM aws.ec2.describe_vpcs``
and ``aws.ec2.describe_vpcs(region := 'eu-west-1')`` are the same scan.
"""

from __future__ import annotations

import gc
import os
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from vgi.catalog import Catalog, ReadOnlyCatalogInterface, Schema, Table
from vgi.catalog.catalog_interface import AttachOpaqueData, CatalogAttachResult

from .operations import Operation, load_operations
from .options import ATTACH_OPTION_SPECS, AttachOptions
from .runtime import make_function

CATALOG_NAME = "aws"
SOURCE_URL = "https://github.com/Query-farm/vgi-aws"
DEFAULT_SCHEMA = "sts"  # schema used for unqualified names
CATALOG_COMMENT = (
    "The AWS API as SQL: every read-only operation of every AWS service is a function, "
    "one schema per service."
)

#: Comma-separated botocore service names: build the catalog for only these (development).
SERVICES_ENV = "VGI_AWS_SERVICES"


def build_catalog(operations: Iterable[Operation]) -> Catalog:
    functions: dict[str, list[Any]] = {}
    tables: dict[str, list[Table]] = {}
    for op in operations:
        fn = make_function(op)
        functions.setdefault(op.schema, []).append(fn)
        if not op.required_arguments:
            tables.setdefault(op.schema, []).append(Table(name=op.name, function=fn, comment=op.description))
    schemas = [
        Schema(path=[name], functions=functions[name], tables=tables.get(name, []))
        for name in sorted(functions)
    ]
    default = DEFAULT_SCHEMA if DEFAULT_SCHEMA in functions else schemas[0].path[0]
    return Catalog(
        name=CATALOG_NAME,
        default_schema=default,
        schemas=schemas,
        comment=CATALOG_COMMENT,
        source_url=SOURCE_URL,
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


class AwsCatalog(ReadOnlyCatalogInterface):
    """The catalog's ATTACH: validate the options and carry them to every call."""

    catalog = AWS_CATALOG
    catalog_name = CATALOG_NAME
    attach_option_specs = ATTACH_OPTION_SPECS

    def catalog_attach(self, *, name: str, options: dict[str, Any], **kwargs: Any) -> CatalogAttachResult:
        result = super().catalog_attach(name=name, options=options, **kwargs)
        payload = AttachOptions.from_attach(options).to_bytes()
        return replace(result, attach_opaque_data=AttachOpaqueData(payload), attach_opaque_data_required=True)
