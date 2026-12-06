import json

import pytest
from botocore.model import ServiceModel

from aws_worker.operations import MANIFEST_PATH, ManifestError, load_manifest
from tools.generate_manifest import _detect_tokens, build, dump


def test_committed_manifest_matches_all_installed_models():
    generated, stats, _ = build()
    assert dump(generated) == MANIFEST_PATH.read_text(), "Run make codegen after changing botocore or the generator"
    assert stats["exposed"] > 8000
    # Independently list writes and misleading read-shaped operations that mutate state.
    for service, name in [
        ("ec2", "RunInstances"),
        ("s3", "PutObject"),
        ("iam", "CreateUser"),
        ("cognito-identity", "GetId"),
        ("cognito-identity", "GetOpenIdToken"),
        ("cognito-identity", "GetOpenIdTokenForDeveloperIdentity"),
        ("iot", "GetRegistrationCode"),
    ]:
        assert name not in generated["services"].get(service, {}).get("operations", {})


def test_manifest_version_mismatch_fails(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({"botocore": "0.0.0", "services": {}}))
    with pytest.raises(ManifestError, match="make codegen"):
        load_manifest(path)


def test_operation_arguments_hide_pagination_and_keep_aws_names(operations):
    op = operations["ec2.DescribeVpcs"]
    assert "NextToken" not in {a.member for a in op.arguments}
    assert "MaxResults" not in {a.member for a in op.arguments}
    assert "VpcId" in op.output_schema.names
    assert operations["dynamodb.DescribeTable"].required_arguments[0].member == "TableName"
    assert "LastEvaluatedKey" not in operations["dynamodb.Scan"].output_schema.names


@pytest.mark.parametrize(
    ("inputs", "outputs", "expected"),
    [
        (["NextToken"], ["NextToken"], (["NextToken"], ["NextToken"])),
        (["Marker"], ["NextMarker"], (["Marker"], ["NextMarker"])),
        ([], ["AccessToken"], None),
        ([], ["NextToken"], "no matching input"),
        (["NextToken", "Marker"], ["NextToken", "Marker"], "several cursors"),
    ],
)
def test_cursor_detection_fails_closed(inputs, outputs, expected):
    model = ServiceModel(
        {
            "metadata": {"serviceId": "Example"},
            "operations": {
                "ListThings": {
                    "name": "ListThings",
                    "input": {"shape": "Input"},
                    "output": {"shape": "Output"},
                }
            },
            "shapes": {
                "String": {"type": "string"},
                "Input": {"type": "structure", "members": {n: {"shape": "String"} for n in inputs}},
                "Output": {"type": "structure", "members": {n: {"shape": "String"} for n in outputs}},
            },
        }
    )
    result = _detect_tokens(model.operation_model("ListThings"))
    assert expected in result if isinstance(expected, str) else result == expected
