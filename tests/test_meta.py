"""Discovery metadata: tags, examples, column comments and declared result types."""

import json

import pyarrow as pa
import pytest

from aws_worker import meta
from aws_worker.operations import REGION_COLUMN


@pytest.fixture(scope="module")
def catalog_module():
    from aws_worker import catalog

    return catalog


def test_catalog_tags_are_complete_and_json_is_valid():
    tags = meta.CATALOG_TAGS
    for key in ("vgi.title", "vgi.subtitle", "vgi.doc_llm", "vgi.doc_md", "vgi.license", "vgi.copyright"):
        assert tags[key]
    assert len(meta.CATALOG_COMMENT) <= 300
    assert {t["name"] for t in json.loads(tags["vgi.agent_test_tasks"])} == {t["name"] for t in meta.AGENT_TEST_TASKS}
    for example in json.loads(tags["vgi.executable_examples"]):
        assert "aws." in example["sql"]
    assert json.loads(tags["vgi.keywords"])


def test_keywords_are_deduplicated_case_insensitively():
    assert json.loads(meta.keywords_array(["EC2", "ec2", " ", "", "VPC"])) == ["EC2", "VPC"]


def test_object_tags_for_a_scan(operations):
    op = operations["ec2.DescribeVpcs"]
    tags = meta.object_tags(op)
    assert tags["vgi.title"] == "Vpcs"
    assert tags["vgi.category"] == "describe"
    assert "vgi.result_columns_schema" not in tags
    examples = json.loads(tags["vgi.example_queries"])
    assert examples[0]["sql"].startswith(f"SELECT {REGION_COLUMN}, ")
    assert "FROM aws.ec2.describe_vpcs LIMIT 10" in examples[0]["sql"]
    assert "WHERE _aws_region IN" in examples[1]["sql"]
    assert "```" not in tags["vgi.doc_md"]
    assert "positional" not in tags["vgi.doc_llm"]


def test_object_tags_for_a_lookup(operations):
    op = operations["dynamodb.DescribeTable"]
    source = operations["dynamodb.ListTables"]
    tags = meta.object_tags(op, source)
    assert tags["vgi.title"] == "Table"
    columns = json.loads(tags["vgi.result_columns_schema"])
    assert [c["name"] for c in columns] == op.output_schema.names
    assert all(c["description"] for c in columns)
    examples = json.loads(tags["vgi.example_queries"])
    assert (
        examples[0]["sql"]
        == f"SELECT {REGION_COLUMN}, \"Table\" FROM aws.dynamodb.describe_table('example-table-name');"
    )
    assert "`TableName`" in tags["vgi.doc_llm"]
    assert "| `TableName` | positional |" in tags["vgi.doc_md"]


def test_global_and_account_wide_operations(operations):
    users = meta.object_tags(operations["iam.ListUsers"])
    assert "aws-global" in users["vgi.doc_llm"]
    assert len(json.loads(users["vgi.example_queries"])) == 1
    identity = meta.doc_llm(operations["sts.GetCallerIdentity"])
    assert "account-wide" in identity


def test_sensitive_operations_say_they_are_never_cached(operations):
    op = operations["secretsmanager.GetSecretValue"]
    assert op.sensitive
    assert "never cached" in meta.doc_llm(op)


def test_lookup_sources_pair_a_scan_column_with_the_argument(operations):
    ops = [operations["dynamodb.ListBackups"], operations["dynamodb.DescribeBackup"]]
    sources = meta.lateral_sources(ops)
    assert sources == {"describe_backup": operations["dynamodb.ListBackups"]}
    examples = meta.op_examples(ops[1], sources["describe_backup"])
    assert 'FROM aws.dynamodb.list_backups AS s, aws.dynamodb.describe_backup(s."BackupArn") AS d' in examples[1]["sql"]


def test_reserved_names_are_quoted_only_in_function_calls():
    class Fake:
        schema, name = "lambda", "get_alias"

    assert meta.qualified_name(Fake()) == "aws.lambda.get_alias"
    assert meta.qualified_name(Fake(), call=True) == 'aws."lambda".get_alias'


def test_titles_are_short(operations):
    for op in operations.values():
        title = meta.title(op)
        assert len(title) <= 32 and len(title.split()) <= 4, title
        assert meta._norm(title) != meta._norm(op.name)


def test_placeholders(operations):
    ops = operations
    assert meta._placeholder(ops["dynamodb.DescribeBackup"], ops["dynamodb.DescribeBackup"].required_arguments[0]) == (
        "'arn:aws:dynamodb:us-east-1:123456789012:example'"
    )
    tagging = ops["s3.GetBucketTagging"]
    assert [meta._placeholder(tagging, a) for a in tagging.required_arguments] == ["'example-bucket'"]


def test_schema_metadata(operations):
    ops = [op for op in operations.values() if op.service == "ec2"]
    tags = meta.schema_tags(ops)
    assert tags["vgi.title"] == "EC2 API"
    assert {c["name"] for c in json.loads(tags["vgi.categories"])} == {"describe", "get", "list", "search"}
    assert all("aws.ec2." in e["sql"] for e in json.loads(tags["vgi.example_queries"]))
    assert "describe_vpcs" not in tags["vgi.doc_llm"]
    assert "botocore `ec2`" in meta.schema_comment(ops)


def test_schema_title_falls_back_when_names_restate_the_schema():
    from types import SimpleNamespace

    metadata = {"serviceId": "Resource Groups Tagging API", "serviceFullName": "AWS Resource Groups Tagging API"}
    fake = SimpleNamespace(
        schema="resourcegroupstaggingapi", model=SimpleNamespace(service_model=SimpleNamespace(metadata=metadata))
    )
    assert meta.schema_title(fake) == "AWS Resource Groups Tagging"


def test_descriptions_are_made_distinct_and_substantive(operations):
    a, b = operations["ec2.DescribeVpcs"], operations["ec2.DescribeSubnets"]
    a.__dict__["description"] = "Lists things."
    b.__dict__["description"] = "lists  things."
    try:
        assert meta.unique_descriptions([a, b]) == {
            a.qualified: "Lists things. (ec2.DescribeVpcs)",
            b.qualified: "lists  things. (ec2.DescribeSubnets)",
        }
        assert meta.substantive_description(a) == (
            "Lists things: the read-only DescribeVpcs operation of Amazon Elastic Compute Cloud (EC2)."
        )
    finally:
        a.__dict__.pop("description")
        b.__dict__.pop("description")
    assert meta.substantive_description(a) is None


def test_column_comments(operations):
    op = operations["ec2.DescribeVpcs"]
    assert "region" in meta.column_comment(op, REGION_COLUMN)
    assert "CIDR" in meta.column_comment(op, "CidrBlock")
    schema = meta.commented_schema(op)
    assert all(f.metadata and f.metadata[b"comment"] for f in schema)
    assert meta.column_comment(op, "NoSuchMember") == "The NoSuchMember member of the DescribeVpcs response."


def test_column_comments_drop_placeholder_words(operations, monkeypatch):
    op = operations["ec2.DescribeVpcs"]
    member = op.row_shape.members["CidrBlock"]
    monkeypatch.setattr(member, "documentation", "Placeholder.")
    assert meta.column_comment(op, "CidrBlock") == "The CidrBlock member of the DescribeVpcs response."


def test_duckdb_type_names():
    assert meta.duckdb_type(pa.map_(pa.string(), pa.list_(pa.int64()))) == "MAP(VARCHAR, BIGINT[])"
    assert meta.duckdb_type(pa.struct([pa.field("a b", pa.bool_())])) == 'STRUCT("a b" BOOLEAN)'
    assert meta.duckdb_type(pa.timestamp("us")) == "TIMESTAMP"
    assert meta.duckdb_type(pa.int32()) == "INTEGER"
    with pytest.raises(TypeError):
        meta.duckdb_type(pa.date32())


def test_declared_result_types_match_duckdb(operations):
    haybarn = pytest.importorskip("haybarn")
    con = haybarn.connect()
    for op in operations.values():
        if not op.required_arguments:
            continue
        empty = pa.Table.from_batches([], schema=op.output_schema)  # noqa: F841 - read by DuckDB below
        actual = con.sql("SELECT column_name, column_type FROM (DESCRIBE SELECT * FROM empty)").fetchall()
        declared = con.sql(
            "SELECT * FROM (VALUES " + ", ".join("(?, ?)" for _ in actual) + ")",
            params=[v for c in json.loads(meta.result_columns_schema(op)) for v in (c["name"], c["type"])],
        )
        for (name, want), (dname, dtype) in zip(actual, declared.fetchall(), strict=True):
            assert name == dname
            canon = con.sql(f"SELECT NULL::{dtype} AS x").types[0]
            assert str(canon) == want, (op.qualified, name)


def test_catalog_listings_carry_object_metadata(catalog_module):
    from vgi.catalog.catalog_interface import SchemaObjectType

    iface = catalog_module.AwsCatalog()
    attach = iface.catalog_attach(name="aws", options={}, data_version_spec=None, implementation_version=None)
    common = {"attach_opaque_data": attach.attach_opaque_data, "transaction_opaque_data": None}
    tables = iface.schema_contents(path=["dynamodb"], type=SchemaObjectType.TABLE, **common)
    list_tables = next(t for t in tables if t.name == "list_tables")
    assert list_tables.tags["vgi.category"] == "list"
    assert "vgi.result_columns_schema" not in list_tables.tags
    columns = pa.ipc.read_schema(pa.py_buffer(list_tables.columns))
    assert all(f.metadata and f.metadata[b"comment"] for f in columns)

    functions = iface.schema_contents(path=["dynamodb"], type=SchemaObjectType.TABLE_FUNCTION, **common)
    describe = next(f for f in functions if f.name == "describe_table")
    assert describe.tags["vgi.result_columns_schema"]
    assert describe.examples and describe.examples[0].sql.startswith("SELECT")
    assert iface.schema_contents(path=["dynamodb"], type=SchemaObjectType.VIEW, **common) == []
