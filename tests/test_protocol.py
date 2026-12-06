import sys
from pathlib import Path

import pyarrow as pa
import pytest
from vgi.client import Client, ClientError
from vgi.filter_v2 import DUCKDB_STANDARD_V1
from vgi.filter_v2_builder import build_filter_batch, serialize_filter_batch, value_payload
from vgi.protocol import VgiProtocol

WORKER = [sys.executable, str(Path(__file__).with_name("stub_worker.py"))]
SECRETS = {"prod": {"type": "s3", "key_id": "test-key", "secret": "test-secret"}}


def filters(op):
    expressions = []
    payloads = []
    for i, (name, value) in enumerate([("_aws_region", "us-east-1"), ("VpcId", "vpc-2")]):
        expressions.append(
            {
                "id": str(i),
                "revision": 0,
                "mode": "required",
                "source": "query",
                "expression": {
                    "node": "comparison",
                    "op": "eq",
                    "left": {
                        "node": "column_ref",
                        "column_index": op.output_schema.get_field_index(name),
                        "column_name": name,
                    },
                    "right": {"node": "literal", "value_ref": i},
                },
            }
        )
        payloads.append(value_payload(i, value))
    return build_filter_batch(
        {
            "encoding": "vgi.filters.v2",
            "semantics": DUCKDB_STANDARD_V1,
            "kind": "snapshot",
            "predicates": expressions,
        },
        payloads,
    )


def test_stdio_attach_and_catalog_discovery():
    assert VgiProtocol.protocol_name == "vgi.v3"
    assert VgiProtocol.protocol_version == "3.4.0"
    with Client(WORKER, pool=None) as client:
        attach = client.catalog_attach(
            name="aws",
            options={"secret": "prod", "regions": "us-east-1"},
            data_version_spec=None,
            implementation_version=None,
        )
        assert attach.attach_opaque_data_required
        snapshot = client.load_catalog(attach=attach)
        assert len(snapshot.schemas) == 2
        assert snapshot.fallback_reason is None


def test_stdio_pagination_projection_and_filter_pushdown(operations):
    op = operations["ec2.DescribeVpcs"]
    with Client(WORKER, pool=None) as discovery:
        attach = discovery.catalog_attach(
            name="aws",
            options={"secret": "prod", "regions": "us-east-1,eu-west-1"},
            data_version_spec=None,
            implementation_version=None,
        )
    with Client(WORKER, pool=None, attach_opaque_data=attach.attach_opaque_data) as client:
        batches = list(
            client.table_function(
                function_name="describe_vpcs",
                schema_path=["ec2"],
                secrets=SECRETS,
                # Like the native client, include columns needed to evaluate filters.
                projection_ids=[0, op.output_schema.get_field_index("VpcId")],
                pushdown_filters=serialize_filter_batch(filters(op)),
            )
        )
    assert pa.Table.from_batches(batches).to_pylist() == [{"_aws_region": "us-east-1", "VpcId": "vpc-2"}]


def test_stdio_rejects_missing_credentials():
    with Client(WORKER, pool=None) as discovery:
        attach = discovery.catalog_attach(
            name="aws",
            options={"regions": "us-east-1"},
            data_version_spec=None,
            implementation_version=None,
        )
    with (
        Client(WORKER, pool=None, attach_opaque_data=attach.attach_opaque_data) as client,
        pytest.raises(ClientError, match="No AWS credentials"),
    ):
        list(client.table_function(function_name="describe_vpcs", schema_path=["ec2"]))
