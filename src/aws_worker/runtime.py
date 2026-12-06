"""Turn an :class:`Operation` into a VGI function. One generic runtime serves them all.

An operation with no required input is a **scan** (``TableFunctionGenerator``), and
also a table: ``SELECT * FROM aws.ec2.describe_vpcs``. Its optional inputs are named
arguments, and a ``WHERE _aws_region`` filter chooses the regions called.

  on_init  — resolve the regions and queue one task per region.
  process  — take a few tasks, fetch one page for each concurrently, queue each
             page's continuation, emit the rows. No state is kept between calls:
             the cursor travels in the queue, so this works over HTTP too.

An operation with required input is a **lateral** function (``RowTransformFunction``):
the required members are positional, per-row arguments, so one registration serves
``f('id')``, ``FROM t, f(t.id)`` and ``LATERAL``. Each input batch is fetched
concurrently, deduplicated by key, and every output row maps back to its input row.
A lookup of something that does not exist yields no rows rather than an error.
"""

# No `from __future__ import annotations` here, on purpose. The framework reads the
# type hints of every function class's methods and argument fields at class creation.
# As strings, each hint is compiled and evaluated per class: with ~8,000 classes that
# was about a third of the worker's startup.

import base64
import dataclasses
import json
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Any, ClassVar, cast

import jmespath
import pyarrow as pa
from botocore.exceptions import BotoCoreError, ClientError
from vgi.arguments import Arg
from vgi.cache_control import CacheControl
from vgi.invocation import BindResponse, GlobalInitResponse
from vgi.protocol import VgiOutputCollector
from vgi.table_filter_pushdown import deserialize_filters
from vgi.table_function import (
    BindParams,
    InitParams,
    OutputCollector,
    ProcessParams,
    TableFunctionGenerator,
)
from vgi.table_in_out_function import RowTransformFunction
from vgi_rpc.log import Level

from . import credentials, regions, shapes
from .operations import REGION_COLUMN, Argument, Operation
from .options import AttachOptions, parse_error_mode

log = logging.getLogger(__name__)

#: Max concurrent AWS requests per ``process`` call.
CONCURRENCY = 8
#: Safety valve for a lateral lookup: pages fetched for one key in one region.
MAX_LATERAL_PAGES = 1000

_NOT_FOUND = ("notfound", "nosuch", "doesnotexist", "does_not_exist", "not_found")


class AwsError(RuntimeError):
    """An AWS call failed. The message names the operation and region."""


def _not_found(exc: Exception) -> bool:
    if not isinstance(exc, ClientError):
        return False
    code = str(exc.response.get("Error", {}).get("Code", "")).lower()
    status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return status == 404 or any(marker in code for marker in _NOT_FOUND)


def _describe(op: Operation, region: str, exc: Exception) -> str:
    if isinstance(exc, ClientError):
        error = exc.response.get("Error", {})
        detail = f"{error.get('Code', 'Error')}: {error.get('Message', '')}".strip()
    else:
        detail = f"{type(exc).__name__}: {exc}"
    return f"aws.{op.schema}.{op.name} in {region}: {detail}"


# ---------------------------------------------------------------------------
# Calling AWS
# ---------------------------------------------------------------------------


def _encode_token(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return {"__bytes__": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, dict):
        return {k: _encode_token(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_encode_token(v) for v in value]
    return value


def _decode_token(value: Any) -> Any:
    if isinstance(value, dict):
        if set(value) == {"__bytes__"}:
            return base64.b64decode(value["__bytes__"])
        return {k: _decode_token(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decode_token(v) for v in value]
    return value


def fetch_page(
    client: Any, op: Operation, request: dict[str, Any], tokens: dict[str, Any] | None
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """One call. Returns the response and the tokens for the next page, if there is one."""
    response = getattr(client, op.name)(**{**request, **(tokens or {})})
    if not op.out_tokens:
        return response, None
    if op.more_results and not jmespath.search(op.more_results, response):
        return response, None
    following = {
        key: value
        for key, expr in zip(op.in_tokens, op.out_tokens, strict=True)
        # DynamoDB uses an empty map to signal the end of a scan/query.
        # Numeric cursors may legitimately be zero, so do not test truthiness.
        if (value := jmespath.search(expr, response)) not in (None, "", {}, [])
    }
    if not following:
        return response, None
    if following == tokens:
        raise AwsError(f"aws.{op.schema}.{op.name}: the service returned the same page token twice")
    return response, following


def rows_of(op: Operation, response: dict[str, Any]) -> list[dict[str, Any]]:
    """The rows in one response: the row list's items, or the response itself."""
    if not op.rows:
        return [response]
    cur: Any = response
    for part in op.rows:
        cur = cur.get(part) if isinstance(cur, dict) else None
        if cur is None:
            return []
    return [r for r in cur if isinstance(r, dict)]


def to_batch(schema: pa.Schema, region_rows: list[tuple[str, list[dict[str, Any]]]]) -> pa.RecordBatch:
    """Rows from one or more regions as a batch of ``schema`` (the projected columns)."""
    arrays = []
    for field in schema:
        if field.name == REGION_COLUMN:
            values: list[Any] = [region for region, rows in region_rows for _ in rows]
        else:
            values = [row.get(field.name) for _, rows in region_rows for row in rows]
        arrays.append(shapes.column(values, field.type))
    return pa.RecordBatch.from_arrays(arrays, schema=schema)


def _request(op: Operation, args: Any, arguments: tuple[Argument, ...]) -> dict[str, Any]:
    """The request members set through named arguments (unset ones are not sent)."""
    request = {}
    for arg in arguments:
        value = getattr(args, arg.name, None)
        if value is not None:
            request[arg.member] = shapes.input_value(value, arg.shape)
    return request


def _cache_control(op: Operation, args: Any, options: AttachOptions, *, lateral: bool) -> CacheControl | None:
    if op.sensitive:
        return CacheControl(no_store=True)
    ttl = getattr(args, "cache_ttl", None)
    ttl = options.cache_ttl if ttl is None else ttl
    if ttl and ttl > 0:
        return CacheControl(ttl=int(ttl), per_value=lateral)
    return None


def _error_mode(args: Any, options: AttachOptions) -> str:
    return parse_error_mode(getattr(args, "region_errors", None), what="region_errors") or options.region_errors


# ---------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------


@dataclasses.dataclass(init=False, eq=False, repr=False)
class _CommonArgs:
    """The named arguments every function takes."""

    def __init__(self, **values: Any) -> None:
        # The framework passes every declared field by name. One shared __init__
        # replaces a generated one per operation (see _args_class).
        self.__dict__.update(values)

    region: Annotated[
        str | None,
        Arg(
            "region",
            doc="Region(s) to call: one name, a comma-separated list, or 'all'. Default: the attachment's regions.",
            default=None,
        ),
    ] = None
    region_errors: Annotated[
        str | None,
        Arg(
            "region_errors",
            doc="'fail' or 'skip': whether a failing region fails a multi-region query "
            "or is left out with a warning. Default: the attachment's setting.",
            default=None,
            choices=("fail", "skip"),
        ),
    ] = None
    cache_ttl: Annotated[
        int | None,
        Arg(
            "cache_ttl",
            doc="Seconds DuckDB may reuse this result. Default: the attachment's cache_ttl.",
            default=None,
            ge=0,
        ),
    ] = None


def _args_class(op: Operation) -> type:
    """Required members positional (model order), optional members and the common args named."""
    fields: list[Any] = []
    for i, arg in enumerate(op.required_arguments):
        kind: Any = arg.python_type
        spec = Arg(i, doc=arg.doc, arrow_type=arg.arrow_type, **arg.constraints)
        fields.append((arg.name, Annotated[kind, spec]))
    for arg in op.optional_arguments:
        kind = arg.python_type
        annotation = Annotated[kind | None, Arg(arg.name, doc=arg.doc, default=None, **arg.constraints)]
        fields.append((arg.name, annotation, dataclasses.field(default=None)))
    # Nothing compares, prints or documents these classes, and _CommonArgs.__init__
    # serves them all, so generate none of that: dataclass would otherwise exec an
    # __init__ and render a signature docstring for each of ~8,000 classes.
    return dataclasses.make_dataclass(
        f"{op.op_name}Args",
        fields,
        bases=(_CommonArgs,),
        namespace={"__doc__": f"Arguments of {op.schema}.{op.name}."},
        init=False,
        eq=False,
        repr=False,
    )


# ---------------------------------------------------------------------------
# Scans
# ---------------------------------------------------------------------------


def _pushed_regions(params: InitParams[Any]) -> list[str] | None:
    """The ``_aws_region`` values a WHERE clause restricts the scan to, if it does."""
    pushed = params.init_call.pushdown_filters
    if pushed is None:
        return None
    filters = deserialize_filters(
        pushed, join_keys=params.init_call.join_keys, output_schema=params.init_call.output_schema
    )
    values = filters.get_column_values(REGION_COLUMN)
    return None if values is None else [v for v in values.to_pylist() if v is not None]


def make_scan(op: Operation) -> type[TableFunctionGenerator[Any, None]]:
    """A table function for an operation with no required input."""
    args_class = _args_class(op)
    schema = op.output_schema
    optional = op.optional_arguments

    class _Scan(TableFunctionGenerator[args_class, None]):  # type: ignore[valid-type]
        OPERATION: ClassVar[Operation] = op

        class Meta:
            name = op.name
            description = op.description
            projection_pushdown = True
            filter_pushdown = True
            # DuckDB drops the filters it pushes, so each one must be applied here.
            auto_apply_filters = True

        @classmethod
        def on_bind(cls, params: BindParams[Any]) -> BindResponse:
            credentials.request_secret(params.secrets, AttachOptions.from_bytes(params.attach_opaque_data))
            return BindResponse(output_schema=schema)

        @classmethod
        def on_init(cls, params: InitParams[Any]) -> GlobalInitResponse:
            options = AttachOptions.from_bytes(params.attach_opaque_data)
            creds = credentials.from_secrets(params.secrets, options)
            targets = regions.resolve(op, options, creds, argument=params.args.region, filtered=_pushed_regions(params))
            soft = len(targets) > 1 and _error_mode(params.args, options) == "skip"
            params.storage.queue_push(
                [json.dumps({"r": region, "t": None, "soft": soft}).encode() for region in targets]
            )
            return GlobalInitResponse(max_workers=1)

        @classmethod
        def process(cls, params: ProcessParams[Any], state: None, out: OutputCollector) -> None:
            options = AttachOptions.from_bytes(params.attach_opaque_data)
            creds = credentials.from_secrets(params.secrets, options)
            request = _request(op, params.args, optional)
            vgi_out = cast(VgiOutputCollector, out)

            def fetch(task: dict[str, Any]) -> tuple[dict[str, Any], Any]:
                try:
                    client = credentials.client(op.service, task["r"], creds, options)
                    return task, fetch_page(client, op, request, _decode_token(task["t"]))
                except (ClientError, BotoCoreError) as exc:
                    return task, exc

            while True:
                tasks: list[dict[str, Any]] = []
                while len(tasks) < CONCURRENCY and (item := params.storage.queue_pop()) is not None:
                    tasks.append(json.loads(item))
                if not tasks:
                    out.finish()
                    return
                if len(tasks) == 1:
                    results = [fetch(tasks[0])]
                else:
                    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
                        results = list(pool.map(fetch, tasks))

                region_rows: list[tuple[str, list[dict[str, Any]]]] = []
                following: list[bytes] = []
                for task, result in results:
                    if isinstance(result, Exception):
                        if not task["soft"]:
                            raise AwsError(_describe(op, task["r"], result)) from result
                        vgi_out.client_log(Level.WARN, f"skipped {_describe(op, task['r'], result)}")
                        continue
                    response, tokens = result
                    if tokens:
                        following.append(json.dumps({**task, "t": _encode_token(tokens)}).encode())
                    region_rows.append((task["r"], rows_of(op, response)))
                if following:
                    params.storage.queue_push(following)
                if not any(rows for _, rows in region_rows):
                    continue  # nothing to emit from these pages; take the next ones
                vgi_out.emit(
                    to_batch(params.output_schema, region_rows),
                    cache_control=_cache_control(op, params.args, options, lateral=False),
                )
                return

    _Scan.__name__ = _Scan.__qualname__ = f"{op.schema}_{op.op_name}"
    _Scan.__doc__ = op.description
    return _Scan


# ---------------------------------------------------------------------------
# Lateral functions
# ---------------------------------------------------------------------------


def _fetch_all(client: Any, op: Operation, request: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    tokens: dict[str, Any] | None = None
    for _ in range(MAX_LATERAL_PAGES):
        response, tokens = fetch_page(client, op, request, tokens)
        rows.extend(rows_of(op, response))
        if not tokens:
            return rows
    raise AwsError(f"aws.{op.schema}.{op.name}: more than {MAX_LATERAL_PAGES} pages for one input row")


def make_lateral(op: Operation) -> type[RowTransformFunction[Any]]:
    """A per-row function for an operation with required input."""
    args_class = _args_class(op)
    schema = op.output_schema
    required, optional = op.required_arguments, op.optional_arguments

    class _Lateral(RowTransformFunction[args_class]):  # type: ignore[valid-type]
        OPERATION: ClassVar[Operation] = op

        class Meta:
            name = op.name
            description = op.description

        @classmethod
        def on_bind(cls, params: BindParams[Any]) -> BindResponse:
            credentials.request_secret(params.secrets, AttachOptions.from_bytes(params.attach_opaque_data))
            return BindResponse(output_schema=schema)

        @classmethod
        def process(cls, params: ProcessParams[Any], state: None, batch: pa.RecordBatch, out: OutputCollector) -> None:
            options = AttachOptions.from_bytes(params.attach_opaque_data)
            creds = credentials.from_secrets(params.secrets, options)
            targets = regions.resolve(op, options, creds, argument=params.args.region)
            soft = len(targets) > 1 and _error_mode(params.args, options) == "skip"
            named = _request(op, params.args, optional)
            vgi_out = cast(VgiOutputCollector, out)

            columns = [batch.column(arg.name).to_pylist() for arg in required]
            keys: list[tuple[Any, ...] | None] = [
                None if any(v is None for v in row) else tuple(row) for row in zip(*columns, strict=True)
            ]
            jobs = [(key, region) for key in dict.fromkeys(k for k in keys if k is not None) for region in targets]

            def fetch(job: tuple[tuple[Any, ...], str]) -> Any:
                key, region = job
                request = dict(named)
                for arg, value in zip(required, key, strict=True):
                    request[arg.member] = shapes.input_value(value, arg.shape)
                try:
                    client = credentials.client(op.service, region, creds, options)
                    return _fetch_all(client, op, request)
                except (ClientError, BotoCoreError) as exc:
                    return [] if _not_found(exc) else exc

            if len(jobs) <= 1:
                fetched = [fetch(job) for job in jobs]
            else:
                with ThreadPoolExecutor(max_workers=min(CONCURRENCY, len(jobs))) as pool:
                    fetched = list(pool.map(fetch, jobs))

            found: dict[tuple[Any, ...], list[tuple[str, list[dict[str, Any]]]]] = {}
            for (key, region), result in zip(jobs, fetched, strict=True):
                if isinstance(result, Exception):
                    if not soft:
                        raise AwsError(_describe(op, region, result)) from result
                    vgi_out.client_log(Level.WARN, f"skipped {_describe(op, region, result)}")
                    continue
                found.setdefault(key, []).append((region, result))

            region_rows: list[tuple[str, list[dict[str, Any]]]] = []
            parent_rows: list[int] = []
            for i, row_key in enumerate(keys):
                for region, rows in found.get(row_key, []) if row_key is not None else []:
                    region_rows.append((region, rows))
                    parent_rows.extend([i] * len(rows))
            emit = cast(Callable[..., None], out.emit)
            emit(
                to_batch(params.output_schema, region_rows),
                parent_rows=parent_rows,
                cache_control=_cache_control(op, params.args, options, lateral=True),
            )

    _Lateral.__name__ = _Lateral.__qualname__ = f"{op.schema}_{op.op_name}"
    _Lateral.__doc__ = op.description
    return _Lateral


def make_function(op: Operation) -> type[TableFunctionGenerator[Any, None]] | type[RowTransformFunction[Any]]:
    """The VGI function class for an operation: a scan or a lateral lookup."""
    return make_lateral(op) if op.required_arguments else make_scan(op)
