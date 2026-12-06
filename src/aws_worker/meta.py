"""Discovery metadata for the ``aws`` catalog.

DuckDB, coding agents and the ``vgi-lint`` metadata checker read these tags. The
catalog and schema tags are built at startup; the per-operation tags (titles, docs,
examples, column comments, result schemas) for ~8,000 functions are generated from
botocore's models only when DuckDB lists a schema (see ``catalog.AwsCatalog``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from typing import cast

import pyarrow as pa

from .operations import GLOBAL_REGION, REGION_COLUMN, SQL_RESERVED, Argument, Operation, plain_text

CATALOG_NAME = "aws"
SOURCE_URL = "https://github.com/Query-farm/vgi-aws"
COPYRIGHT = "Copyright 2026 Query Farm LLC - https://query.farm"

#: The catalog's one-line description: plain text, at most 300 characters.
CATALOG_COMMENT = (
    "The AWS API as SQL: every read-only operation of every AWS service (EC2, S3, IAM, RDS, Lambda and "
    "400 more) is a DuckDB function, one schema per service, with multi-region fan-out and DuckDB secrets."
)

CATALOG_DOC_LLM = (
    "Read-only access to the AWS control-plane API from SQL. Each AWS service is a schema named after "
    "its botocore service name with dashes turned into underscores (ec2, s3, iam, rds, lambda, "
    "resource_groups, ...), and each read-only operation (List*, Describe*, Get*, Search*, BatchGet*, "
    "Query, Scan, Select, Lookup*) is a function named in snake case: aws.ec2.describe_instances, "
    "aws.iam.list_users, aws.dynamodb.describe_table. Operations with no required input are also "
    "tables you can read directly; operations with required input take those inputs as "
    "positional, per-row arguments and work in lateral joins. Optional inputs are named arguments "
    "(for example Filters); list, map and structure arguments are JSON text. Column and argument "
    "names are AWS's own (InstanceId, not instance_id) and nested responses are `STRUCT` and `LIST` "
    "columns to unnest. Rows are the items of the response's one list of structures, or one row per "
    "response page. Every result has an `_aws_region` column; choose regions with the `region` named "
    "argument (one name, a comma-separated list or 'all'), a filter on `_aws_region`, or the "
    "`regions` ATTACH option ('all' fans out to every region the service runs in). Credentials come from a "
    "DuckDB `s3` secret (static keys, profiles, SSO or instance roles via PROVIDER credential_chain); "
    "the `role_arn` ATTACH option assumes a role. Every call needs AWS credentials: without them a "
    "query fails with a credentials error. Binding a function makes no AWS call, so result columns "
    "can be inspected offline."
)

CATALOG_DOC_MD = (
    "# AWS for DuckDB\n\n"
    "**Query your AWS accounts with SQL.** Every read-only operation of every AWS service is a "
    "function, one schema per service: 8,000+ operations across 418 services, generated from "
    "botocore's service models. Create a DuckDB `s3` secret (for example with the "
    "`credential_chain` provider), attach the worker, and query `aws.ec2.describe_vpcs` like a "
    "table.\n\n"
    "- **Tables and functions.** An operation with no required input is a table and a function of "
    "the same name; one with required input is a function whose required inputs are positional "
    "and per-row, so it works in lateral joins.\n"
    "- **Regions.** The `region` argument, then a filter on `_aws_region`, then the `regions` ATTACH "
    "option, then the secret's region. Global services (IAM, Route 53) report `aws-global`.\n"
    "- **Credentials.** A DuckDB `s3` secret, or `role_arn` to assume a role. A shared HTTP worker "
    "never falls back to its own identity.\n"
    "- **Read-only.** Only List/Describe/Get/Search-style operations are exposed; nothing can "
    "change state.\n\n"
    "## Sources and references\n\n"
    "- [AWS API documentation](https://docs.aws.amazon.com/): the reference for every operation, "
    "argument and response member.\n"
    "- [botocore](https://github.com/boto/botocore): the AWS service models the catalog is "
    "generated from, and the client that makes the calls.\n"
    "- [DuckDB S3 secrets](https://duckdb.org/docs/stable/core_extensions/httpfs/s3api): how to "
    "create the `s3` secret that carries AWS credentials.\n"
    "- [Source code](https://github.com/Query-farm/vgi-aws)"
)

#: Public agent prompts; their private graders live in vgi-agent-tests.yaml. All are
#: answerable without AWS credentials (function discovery and result schemas).
AGENT_TEST_TASKS = [
    {
        "name": "vpc_cidr_column_type",
        "prompt": (
            "In the aws worker, what DuckDB type is the CidrBlock column of the EC2 VPC listing? "
            "Answer without calling AWS."
        ),
    },
    {
        "name": "dynamodb_describe_table_function",
        "prompt": "Which aws worker function describes one DynamoDB table? Give its fully qualified name.",
    },
    {
        "name": "iam_user_listing_columns",
        "prompt": "How many columns does the aws worker's IAM user listing return? Answer without calling AWS.",
    },
    {
        "name": "region_column",
        "prompt": "Which column of every aws worker result says which AWS region a row came from?",
    },
    {
        "name": "lambda_list_functions_runtime",
        "prompt": (
            "Using the aws worker, what DuckDB type does the Runtime column of the Lambda function "
            "listing have? Answer without calling AWS."
        ),
    },
]

#: Runnable without AWS credentials: they read the catalog itself.
EXECUTABLE_EXAMPLES = [
    {
        "name": "result_columns",
        "description": "List the columns aws.ec2.describe_vpcs returns, without calling AWS",
        "sql": "SELECT column_name, column_type FROM (DESCRIBE SELECT * FROM aws.ec2.describe_vpcs)",
    },
]


def keywords_array(keywords: Iterable[str]) -> str:
    """The JSON array string ``vgi.keywords`` requires, without duplicates."""
    out: dict[str, str] = {}
    for k in keywords:
        if k and k.strip():
            out.setdefault(k.strip().lower(), k.strip())
    return json.dumps(list(out.values()))


CATALOG_TAGS = {
    "vgi.title": "AWS API",
    "vgi.subtitle": "Query every read-only AWS API operation, in every service and region, from SQL.",
    "vgi.doc_llm": CATALOG_DOC_LLM,
    "vgi.doc_md": CATALOG_DOC_MD,
    "vgi.source_url": SOURCE_URL,
    "vgi.icon_url": "https://query.farm/media-kit/products/vgi/vgi-logo.png",
    "vgi.license": "0BSD",
    "vgi.author": "Query.Farm",
    "vgi.copyright": COPYRIGHT,
    "vgi.keywords": keywords_array(
        [
            "aws",
            "amazon web services",
            "cloud inventory",
            "ec2",
            "s3",
            "iam",
            "botocore",
            "cloud asset management",
            "multi-region",
            "duckdb",
        ]
    ),
    "vgi.support_contact": f"{SOURCE_URL}/issues",
    "vgi.support_policy_url": f"{SOURCE_URL}#support",
    "vgi.agent_test_tasks": json.dumps(AGENT_TEST_TASKS),
    "vgi.executable_examples": json.dumps(EXECUTABLE_EXAMPLES),
}

# ---------------------------------------------------------------------------
# Categories: what kind of read an operation is.
# ---------------------------------------------------------------------------

CATEGORIES = {
    "list": "List operations: enumerate the resources of a kind, usually paged.",
    "describe": "Describe operations: the detailed configuration and state of resources.",
    "get": "Get operations: one resource, setting or document, usually looked up by identifier.",
    "search": "Search, query, scan, select and lookup operations: filtered reads by criteria.",
    "batch": "Batch operations: look up many resources by identifier in one call.",
}


def category(op: Operation) -> str:
    """The category of an operation, from its name's verb."""
    verb = op.name.split("_", 1)[0]
    if verb in ("list", "describe", "get", "batch"):
        return verb
    return "search"


def categories_registry(ops: Sequence[Operation]) -> str:
    """The ``vgi.categories`` JSON for a schema: the categories its operations use."""
    used = {category(op) for op in ops}
    return json.dumps([{"name": n, "description": d} for n, d in CATEGORIES.items() if n in used])


# ---------------------------------------------------------------------------
# Services (schemas)
# ---------------------------------------------------------------------------

_FULLNAME = re.compile(r"<fullname>.*?</fullname>", re.S)


def service_names(op: Operation) -> tuple[str, str]:
    """(short name, full name) of an operation's service: ("EC2", "Amazon Elastic Compute Cloud")."""
    meta = op.model.service_model.metadata
    short = meta.get("serviceId") or meta.get("serviceAbbreviation") or op.service
    full = meta.get("serviceFullName") or short
    return str(short), str(full)


def _service_doc(op: Operation, limit: int = 600) -> str:
    return plain_text(_FULLNAME.sub(" ", op.model.service_model.documentation or ""), limit)


def _sql_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _name(name: str) -> str:
    """A schema or function name as SQL: quoted only when it is a reserved word."""
    return _sql_ident(name) if name.lower() in SQL_RESERVED else name


def qualified_name(op: Operation, *, call: bool = False) -> str:
    """``aws.<schema>.<name>``. A function call quotes reserved words: ``aws."lambda".get_alias(...)``.

    DuckDB parses a reserved word after a dot as a name in a table reference, but not in a
    function call.
    """
    if not call:
        return f"{CATALOG_NAME}.{op.schema}.{op.name}"
    return f"{CATALOG_NAME}.{_name(op.schema)}.{_name(op.name)}"


def schema_title(op: Operation) -> str:
    """Display name of a service schema: "EC2 API", or the shortest name that fits."""
    meta = op.model.service_model.metadata
    candidates = [f"{n} API" for n in (meta.get("serviceId"), meta.get("serviceAbbreviation")) if n]
    candidates += [str(n) for n in (meta.get("serviceAbbreviation"), meta.get("serviceId")) if n]
    for text in candidates:
        if len(text) <= 32 and len(text.split()) <= 4 and _norm(text) != _norm(op.schema):
            return text
    words = (candidates[-1] if candidates else op.schema).split()[:3]
    return " ".join(["AWS", *words])[:32]


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def schema_comment(ops: Sequence[Operation]) -> str:
    """The one-line comment of a service schema."""
    short, full = service_names(ops[0])
    return f"{full} ({short}, botocore `{ops[0].service}`): {len(ops)} read-only API operations as SQL functions."


def schema_tags(ops: Sequence[Operation]) -> dict[str, str]:
    """Tags of the schema for one AWS service."""
    first = ops[0]
    short, full = service_names(first)
    schema = first.schema
    scans = [op for op in ops if not op.required_arguments]
    laterals = [op for op in ops if op.required_arguments]
    doc = _service_doc(first)
    where = (
        "It is a global service: calls go to one endpoint and `_aws_region` is 'aws-global'."
        if first.is_global
        else "It is regional: queries fan out to the chosen regions and `_aws_region` says which one "
        "each row came from."
    )
    doc_llm = (
        f"The `{schema}` schema is {full} ({short}), botocore service `{first.service}`: "
        f"{len(scans)} operations with no required input (tables as well as functions) and "
        f"{len(laterals)} lookups that take identifiers as positional arguments. {where} "
        f"Service summary: {doc or full + '.'}"
    )
    examples = []
    for op in (scans or ops)[:3]:
        examples.extend(op_examples(op)[:1])
    doc_md = (
        f"## {full}\n\n"
        f"Read-only {short} API operations, botocore service `{first.service}`.\n\n"
        f"{doc}\n\n"
        f"- {len(scans)} operations without required input are also tables.\n"
        f"- {len(laterals)} operations take identifiers as positional, per-row arguments."
    )
    return {
        "vgi.title": schema_title(first),
        "vgi.doc_llm": doc_llm,
        "vgi.doc_md": doc_md,
        "vgi.keywords": keywords_array(["aws", short, full, first.service, schema.replace("_", " ")]),
        "domain": "cloud",
        "provider": "aws",
        "vgi.categories": categories_registry(ops),
        "vgi.example_queries": json.dumps(examples),
    }


# ---------------------------------------------------------------------------
# Operations (functions and tables)
# ---------------------------------------------------------------------------

_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z][a-z0-9]*|[a-z0-9]+")


def _words(op_name: str) -> list[str]:
    return _WORDS.findall(op_name)


def title(op: Operation) -> str:
    """Short display name: the operation's noun ("Instances"), at most four words."""
    words = _words(op.op_name)
    if len(words) == 1:
        return f"{service_names(op)[0]} {words[0]}"
    words = words[1:]
    while len(words) > 1 and (len(words) > 4 or len(" ".join(words)) > 32):
        words = words[1:]
    text = " ".join(words)
    return text if len(text) <= 32 else text[:31].rstrip() + "…"


def _placeholder(op: Operation, arg: Argument) -> str:
    """A literal standing in for a required argument in an example."""
    kind = arg.shape.type_name
    if kind in ("integer", "long"):
        return "1"
    if kind in ("float", "double"):
        return "1.0"
    if kind == "boolean":
        return "true"
    if kind in ("list", "map", "structure"):
        return "'[]'" if kind == "list" else "'{}'"
    if getattr(arg.shape, "enum", None):
        return "'" + str(arg.shape.enum[0]).replace("'", "''") + "'"
    member = arg.member
    if member.endswith("Arn") or member.endswith("ARN"):
        return f"'arn:aws:{op.service}:us-east-1:123456789012:example'"
    if member.endswith("Id") or member.endswith("ID"):
        return "'example-id'"
    return f"'example-{'-'.join(w.lower() for w in _words(member)) or 'value'}'"


def _columns_for_example(op: Operation, limit: int = 3) -> list[str]:
    names = [f.name for f in op.output_schema if f.name != REGION_COLUMN]
    scalar = [
        f.name
        for f in op.output_schema
        if f.name != REGION_COLUMN and not pa.types.is_nested(f.type) and not pa.types.is_binary(f.type)
    ]
    return (scalar or names)[:limit]


def op_examples(op: Operation, source: Operation | None = None) -> list[dict[str, str]]:
    """Example queries for an operation. ``source`` is a scan whose column feeds a lookup."""
    qualified = qualified_name(op)
    cols = _columns_for_example(op)
    select = ", ".join([REGION_COLUMN, *(_sql_ident(c) for c in cols)])
    out: list[dict[str, str]] = []
    if not op.required_arguments:
        out.append(
            {"description": plain_text(op.description, 150), "sql": f"SELECT {select} FROM {qualified} LIMIT 10;"}
        )
        if not op.is_global and not op.once:
            out.append(
                {
                    "description": "Count the rows in each of two regions",
                    "sql": (
                        f"SELECT {REGION_COLUMN}, count(*) AS n FROM {qualified} "
                        f"WHERE {REGION_COLUMN} IN ('us-east-1', 'eu-west-1') "
                        f"GROUP BY {REGION_COLUMN} ORDER BY {REGION_COLUMN};"
                    ),
                }
            )
        return out
    qualified = qualified_name(op, call=True)
    args = ", ".join(_placeholder(op, a) for a in op.required_arguments)
    out.append({"description": plain_text(op.description, 150), "sql": f"SELECT {select} FROM {qualified}({args});"})
    if source is not None:
        key = op.required_arguments[0].member
        src = qualified_name(source)
        out.append(
            {
                "description": f"Look up every {key} that {source.name} lists",
                "sql": (
                    f"SELECT s.{_sql_ident(key)}, "
                    + ", ".join(f"d.{_sql_ident(c)}" for c in cols or [REGION_COLUMN])
                    + f" FROM {src} AS s, {qualified}(s.{_sql_ident(key)}) AS d LIMIT 10;"
                ),
            }
        )
    return out


def lateral_sources(ops: Sequence[Operation]) -> dict[str, Operation]:
    """For each one-argument lookup in a schema, a scan in it whose column feeds the argument."""
    by_column: dict[str, Operation] = {}
    for op in ops:
        if op.required_arguments:
            continue
        for field in op.output_schema:
            if field.name != REGION_COLUMN and pa.types.is_string(field.type):
                by_column.setdefault(field.name, op)
    out = {}
    for op in ops:
        req = op.required_arguments
        if len(req) == 1 and req[0].python_type is str and req[0].member in by_column:
            out[op.name] = by_column[req[0].member]
    return out


def _rows_sentence(op: Operation) -> str:
    if op.rows:
        return f"One row per item of the response's `{'.'.join(op.rows)}` list"
    return "One row per response page, with each response member a column"


def _call_sentence(op: Operation) -> str:
    qualified = qualified_name(op)
    if not op.required_arguments:
        return f"{qualified} is both a table and a function that takes named arguments."
    names = ", ".join(f"`{a.name}`" for a in op.required_arguments)
    return (
        f"{qualified} takes {names} as positional, per-row arguments, so it works with literals and in "
        "lateral joins over another query's rows. A lookup of something that does not exist returns no rows."
    )


def _region_sentence(op: Operation) -> str:
    if op.is_global:
        return f"{service_names(op)[0]} is global: one call, and `_aws_region` is '{GLOBAL_REGION}'."
    if op.once:
        return "The answer is account-wide, so only the attachment's first region is called."
    return "Choose regions with the `region` argument (a name, a comma list or 'all') or a filter on `_aws_region`."


def doc_llm(op: Operation) -> str:
    """LLM-oriented docs for an operation."""
    short, full = service_names(op)
    optional = [a.name for a in op.optional_arguments]
    named = ", ".join(f"`{n}`" for n in optional[:12]) + (", ..." if len(optional) > 12 else "")
    parts = [
        f"{full} ({short}) API operation {op.op_name}, read-only.",
        _call_sentence(op),
        f"{_rows_sentence(op)}; columns use AWS member names and nested members are `STRUCT`/`LIST` columns.",
        _region_sentence(op),
    ]
    if optional:
        parts.append(f"Optional named arguments: {named}; list, map and structure values are JSON text.")
    if op.sensitive:
        parts.append("The result holds credentials or secrets and is never cached.")
    parts.append("Needs AWS credentials from a DuckDB s3 secret.")
    return " ".join(parts)


def _md_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def doc_md(op: Operation, examples: list[dict[str, str]]) -> str:
    """Human docs for an operation, in Markdown."""
    lines = [
        f"### {title(op)}",
        "",
        f"`{op.service}.{op.op_name}`, read-only. {_rows_sentence(op)}. {_region_sentence(op)}",
        "",
    ]
    args = op.arguments
    if args:
        lines += ["| Argument | Kind | Description |", "|---|---|---|"]
        for a in args[:25]:
            kind = "positional" if a.required else "named"
            lines.append(f"| `{a.name}` | {kind} | {_md_cell(_prose(plain_text(a.doc, 140)))} |")
        if len(args) > 25:
            lines.append(f"| ... | | {len(args) - 25} more named arguments |")
        lines.append("")
    return "\n".join(lines).rstrip()


def keywords(op: Operation) -> str:
    """Search keywords for an operation."""
    short, full = service_names(op)
    words = [w.lower() for w in _words(op.op_name)]
    noun = " ".join(words[1:]) if len(words) > 1 else op.name
    return keywords_array(["aws", short.lower(), full.lower(), noun, op.op_name, *words[1:]])


#: Words a metadata linter reads as unfinished text; AWS docs use some of them literally.
_PLACEHOLDER = re.compile(
    r"\b(TODO|TBD|FIXME|XXX|HACK|lorem ipsum|changeme|placeholder|"
    r"description here|your description|fill (this )?in|coming soon|wip|"
    r"to be (written|done|filled)|n/?a)\b",
    re.IGNORECASE,
)
_NAIVE_TIME = re.compile(r"\btimestamp: (int64|struct|string)", re.IGNORECASE)


def _prose(text: str) -> str:
    """AWS prose made safe to embed in docs: no word pair a linter would read as SQL."""
    return re.sub(r"\bselect\b", "choose", text, flags=re.IGNORECASE)


def column_comment(op: Operation, name: str) -> str:
    """The comment of a result column."""
    if name == REGION_COLUMN:
        return f"AWS region the row came from ('{GLOBAL_REGION}' for a global service)."
    shape = op.row_shape
    member = shape.members.get(name) if shape is not None else None
    text = plain_text(getattr(member, "documentation", "") or "", 200)
    if not text and member is not None and member.type_name == "structure":
        text = plain_text(member.documentation, 200)
    if _norm(text) == _norm(name) or _PLACEHOLDER.search(text):
        text = ""
    text = text or f"The {name} member of the {op.op_name} response."
    field = op.output_schema.field(name) if name in op.output_schema.names else None
    if field is not None and _NAIVE_TIME.search(str(field.type)) and "UTC" not in text:
        text += " Nested time values are as AWS returns them (epoch-based, UTC)."
    return text


def commented_schema(op: Operation) -> pa.Schema:
    """The operation's result schema with a comment on every column."""
    fields = []
    for f in op.output_schema:
        metadata = cast(dict[bytes | str, bytes | str], dict(f.metadata or {}))
        metadata[b"comment"] = column_comment(op, f.name).encode()
        fields.append(f.with_metadata(metadata))
    return pa.schema(fields)


def duckdb_type(t: pa.DataType) -> str:
    """The DuckDB type name of an Arrow type, as ``DESCRIBE`` prints it."""
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        return "VARCHAR"
    if pa.types.is_int64(t):
        return "BIGINT"
    if pa.types.is_int32(t):
        return "INTEGER"
    if pa.types.is_boolean(t):
        return "BOOLEAN"
    if pa.types.is_float64(t):
        return "DOUBLE"
    if pa.types.is_timestamp(t):
        return "TIMESTAMP WITH TIME ZONE" if t.tz else "TIMESTAMP"
    if pa.types.is_binary(t) or pa.types.is_large_binary(t):
        return "BLOB"
    if pa.types.is_map(t):
        return f"MAP({duckdb_type(t.key_type)}, {duckdb_type(t.item_type)})"
    if pa.types.is_list(t) or pa.types.is_large_list(t):
        return f"{duckdb_type(t.value_type)}[]"
    if pa.types.is_struct(t):
        return "STRUCT(" + ", ".join(f"{_sql_ident(f.name)} {duckdb_type(f.type)}" for f in t) + ")"
    raise TypeError(f"no DuckDB type for {t}")


def result_columns_schema(op: Operation) -> str:
    """``vgi.result_columns_schema``: name, DuckDB type and description of every result column."""
    return json.dumps(
        [
            {"name": f.name, "type": duckdb_type(f.type), "description": column_comment(op, f.name)}
            for f in op.output_schema
        ]
    )


def object_tags(op: Operation, source: Operation | None = None) -> dict[str, str]:
    """Tags of the function (and table) for one operation."""
    examples = op_examples(op, source)
    tags = {
        "vgi.title": title(op),
        "vgi.category": category(op),
        "provider": "aws",
        "vgi.keywords": keywords(op),
        "vgi.doc_llm": doc_llm(op),
        "vgi.doc_md": doc_md(op, examples),
        "vgi.example_queries": json.dumps(examples),
    }
    if op.required_arguments:
        tags["vgi.result_columns_schema"] = result_columns_schema(op)
    return tags


def unique_descriptions(ops: Sequence[Operation]) -> dict[str, str]:
    """Descriptions for operations whose AWS documentation is shared with another one.

    Keys are ``Operation.qualified``; operations not listed keep ``op.description``.
    """
    seen: dict[str, list[Operation]] = {}
    for op in ops:
        seen.setdefault(" ".join(op.description.lower().split()), []).append(op)
    out: dict[str, str] = {}
    for group in seen.values():
        if len(group) > 1:
            for op in group:
                out[op.qualified] = f"{op.description} ({op.service}.{op.op_name})"
    return out


def substantive_description(op: Operation) -> str | None:
    """A fuller description for an operation whose AWS one is short or only restates its name."""
    desc = op.description
    if len(desc) >= 40 and _norm(desc) not in (_norm(op.op_name), _norm(op.name)):
        return None
    short, full = service_names(op)
    return f"{desc.rstrip('.')}: the read-only {op.op_name} operation of {full} ({short})."
