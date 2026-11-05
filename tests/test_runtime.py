import json
from collections import deque
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pyarrow as pa
import pytest
from botocore.stub import Stubber

from vgi_aws import runtime
from vgi_aws.options import AttachOptions


class Queue:
    def __init__(self):
        self.items = deque()

    def queue_push(self, items):
        self.items.extend(items)

    def queue_pop(self):
        return self.items.popleft() if self.items else None


class Output:
    def __init__(self):
        self.batches = []
        self.metadata = []
        self.warnings = []
        self.finished = False

    def emit(self, batch, **kwargs):
        self.batches.append(batch)
        self.metadata.append(kwargs)

    def finish(self):
        self.finished = True

    def client_log(self, level, message):
        self.warnings.append(message)


def params(op, **options):
    return SimpleNamespace(
        args=SimpleNamespace(region=None, region_errors=None, cache_ttl=None),
        attach_opaque_data=AttachOptions(**options).to_bytes(),
        secrets={"test": {"type": "s3", "key_id": "test", "secret": "test"}},
        storage=Queue(),
        output_schema=op.output_schema,
        init_call=SimpleNamespace(pushdown_filters=None),
    )


def test_fetch_pages_validates_requests_and_stops(operations, aws_client):
    op = operations["ec2.DescribeVpcs"]
    client = aws_client("ec2")
    with Stubber(client) as stub:
        stub.add_response("describe_vpcs", {"Vpcs": [{"VpcId": "vpc-1"}], "NextToken": "next"}, {})
        stub.add_response("describe_vpcs", {"Vpcs": [{"VpcId": "vpc-2"}]}, {"NextToken": "next"})
        first, tokens = runtime.fetch_page(client, op, {}, None)
        second, tokens = runtime.fetch_page(client, op, {}, tokens)
        assert tokens is None
        assert runtime.rows_of(op, first) + runtime.rows_of(op, second) == [
            {"VpcId": "vpc-1"},
            {"VpcId": "vpc-2"},
        ]
        stub.assert_no_pending_responses()


@pytest.mark.parametrize("cursor", [None, "", {}])
def test_empty_cursor_finishes_pagination(operations, cursor):
    op = operations["dynamodb.Scan"]
    client = Mock()
    client.scan.return_value = {"Items": [], "LastEvaluatedKey": cursor}
    _, following = runtime.fetch_page(client, op, {"TableName": "table"}, None)
    assert following is None


def test_repeated_tokens_fail_instead_of_returning_partial_data(operations):
    client = Mock()
    client.describe_vpcs.return_value = {"NextToken": "same"}
    with pytest.raises(runtime.AwsError, match="same page token"):
        runtime.fetch_page(client, operations["ec2.DescribeVpcs"], {}, {"NextToken": "same"})


def test_more_results_flag_and_page_limit(operations, monkeypatch):
    client = Mock()
    client.list_users.return_value = {"Users": [], "Marker": "echo", "IsTruncated": False}
    assert runtime.fetch_page(client, operations["iam.ListUsers"], {}, None)[1] is None
    client.describe_vpcs.side_effect = [{"NextToken": "one"}, {"NextToken": "two"}]
    monkeypatch.setattr(runtime, "MAX_LATERAL_PAGES", 2)
    with pytest.raises(runtime.AwsError, match="more than 2 pages"):
        runtime._fetch_all(client, operations["ec2.DescribeVpcs"], {})


def test_binary_compound_cursor_survives_queue_serialization():
    cursor = {"ExclusiveStartKey": {"ID": {"B": b"\x00\xff"}, "Values": [b"abc", "text"]}}
    assert runtime._decode_token(json.loads(json.dumps(runtime._encode_token(cursor)))) == cursor


def test_scan_lifecycle_follows_empty_pages_and_projects_columns(operations, aws_client, monkeypatch):
    op = operations["ec2.DescribeVpcs"]
    client = aws_client("ec2")
    monkeypatch.setattr(runtime.credentials, "client", lambda *args: client)
    call = params(op, secret="test", regions=("us-east-1",), cache_ttl=60)
    call.output_schema = pa.schema([op.output_schema.field("_aws_region"), op.output_schema.field("VpcId")])
    scan = runtime.make_scan(op)
    out = Output()
    with Stubber(client) as stub:
        stub.add_response("describe_vpcs", {"Vpcs": [], "NextToken": "next"}, {})
        stub.add_response("describe_vpcs", {"Vpcs": [{"VpcId": "vpc-1"}]}, {"NextToken": "next"})
        scan.on_init(call)
        scan.process(call, None, out)
        scan.process(call, None, out)
        stub.assert_no_pending_responses()
    assert out.finished
    assert out.batches[0].to_pylist() == [{"_aws_region": "us-east-1", "VpcId": "vpc-1"}]
    assert out.metadata[0]["cache_control"].ttl == 60


@pytest.mark.parametrize(
    ("mode", "targets", "fails"),
    [
        ("fail", ("us-east-1", "eu-west-1"), True),
        ("skip", ("us-east-1", "eu-west-1"), False),
        ("skip", ("eu-west-1",), True),
    ],
)
def test_scan_region_error_policy(operations, aws_client, monkeypatch, mode, targets, fails):
    op = operations["ec2.DescribeVpcs"]
    good, bad = aws_client("ec2"), aws_client("ec2")
    monkeypatch.setattr(
        runtime.credentials, "client", lambda service, region, *args: good if region == "us-east-1" else bad
    )
    call = params(op, secret="test", regions=targets, region_errors=mode)
    scan = runtime.make_scan(op)
    out = Output()
    with Stubber(good) as good_stub, Stubber(bad) as bad_stub:
        if "us-east-1" in targets:
            good_stub.add_response("describe_vpcs", {"Vpcs": [{"VpcId": "vpc-1"}]}, {})
        bad_stub.add_client_error("describe_vpcs", "AccessDenied", "denied", expected_params={})
        scan.on_init(call)
        if fails:
            with pytest.raises(runtime.AwsError, match="eu-west-1.*AccessDenied"):
                scan.process(call, None, out)
        else:
            scan.process(call, None, out)
            assert len(out.warnings) == 1
            assert out.batches[0].column("VpcId").to_pylist() == ["vpc-1"]
        good_stub.assert_no_pending_responses()
        bad_stub.assert_no_pending_responses()


def test_lateral_deduplicates_maps_parent_rows_and_skips_nulls(operations, aws_client, monkeypatch):
    op = operations["dynamodb.DescribeTable"]
    client = aws_client("dynamodb")
    monkeypatch.setattr(runtime.credentials, "client", lambda *args: client)
    call = params(op, secret="test", regions=("us-east-1",))
    batch = pa.record_batch([["table", None, "table"]], names=["TableName"])
    out = Output()
    with Stubber(client) as stub:
        stub.add_response(
            "describe_table", {"Table": {"TableName": "table", "ItemCount": 7}}, {"TableName": "table"}
        )
        runtime.make_lateral(op).process(call, None, batch, out)
        stub.assert_no_pending_responses()
    assert out.metadata[0]["parent_rows"] == [0, 2]
    assert [r["Table"]["ItemCount"] for r in out.batches[0].to_pylist()] == [7, 7]


@pytest.mark.parametrize(
    ("code", "fails"), [("ResourceNotFoundException", False), ("AccessDeniedException", True)]
)
def test_lateral_missing_resource_is_empty_but_permission_error_fails(
    operations, aws_client, monkeypatch, code, fails
):
    op = operations["dynamodb.DescribeTable"]
    client = aws_client("dynamodb")
    monkeypatch.setattr(runtime.credentials, "client", lambda *args: client)
    call = params(op, secret="test", regions=("us-east-1",))
    batch = pa.record_batch([["table"]], names=["TableName"])
    out = Output()
    with Stubber(client) as stub:
        stub.add_client_error("describe_table", code, expected_params={"TableName": "table"})
        if fails:
            with pytest.raises(runtime.AwsError, match=code):
                runtime.make_lateral(op).process(call, None, batch, out)
        else:
            runtime.make_lateral(op).process(call, None, batch, out)
            assert out.batches[0].num_rows == 0
            assert out.metadata[0]["parent_rows"] == []


def test_sensitive_results_are_never_cached(operations):
    op = operations["secretsmanager.GetSecretValue"]
    assert op.sensitive
    assert runtime._cache_control(
        op, SimpleNamespace(cache_ttl=600), AttachOptions(cache_ttl=60), lateral=True
    ).no_store
    ordinary = replace(op, sensitive=False)
    assert (
        runtime._cache_control(
            ordinary, SimpleNamespace(cache_ttl=0), AttachOptions(cache_ttl=60), lateral=True
        )
        is None
    )


def test_bind_requests_named_secret(operations):
    for key in ("ec2.DescribeVpcs", "dynamodb.DescribeTable"):
        op = operations[key]
        call = SimpleNamespace(attach_opaque_data=AttachOptions(secret="prod").to_bytes(), secrets=Mock())
        assert runtime.make_function(op).on_bind(call).output_schema == op.output_schema
        call.secrets.get.assert_called_once_with("s3", name="prod")
