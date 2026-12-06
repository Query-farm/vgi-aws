import subprocess
import sys
from unittest.mock import Mock

import pytest

from aws_worker.operations import load_manifest
from aws_worker.options import AttachOptions


@pytest.fixture
def catalog_module(monkeypatch):
    # Construct every generated function: catches model/type and SDK API changes.
    monkeypatch.delenv("VGI_AWS_SERVICES", raising=False)
    from aws_worker import catalog

    return catalog


def test_full_catalog_builds_and_only_optional_functions_are_tables(catalog_module):
    catalog = catalog_module.AWS_CATALOG
    manifest = load_manifest()
    assert len(catalog.schemas) == len(manifest["services"])
    assert sum(len(schema.functions) for schema in catalog.schemas) == sum(
        len(service["operations"]) for service in manifest["services"].values()
    )
    for schema in catalog.schemas:
        assert {table.name for table in schema.tables} == {
            function.OPERATION.name for function in schema.functions if not function.OPERATION.required_arguments
        }


def test_catalog_and_haybarn_shut_down_cleanly(monkeypatch):
    monkeypatch.setenv("VGI_AWS_SERVICES", "sts")
    result = subprocess.run(
        [sys.executable, "-c", "import haybarn; import aws_worker.catalog"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_catalog_attach_round_trips_options(catalog_module):
    result = catalog_module.AwsCatalog().catalog_attach(
        name="aws",
        options={"secret": "prod", "regions": "us-east-1", "cache_ttl": 30},
        data_version_spec=None,
        implementation_version=None,
    )
    assert result.attach_opaque_data_required
    assert AttachOptions.from_bytes(result.attach_opaque_data) == AttachOptions(
        secret="prod",
        regions=("us-east-1",),
        cache_ttl=30,
    )


def test_service_selection_and_default_schema(catalog_module, operations, monkeypatch):
    monkeypatch.setenv("VGI_AWS_SERVICES", " ec2,iam,ec2 ")
    assert catalog_module._selected_services() == {"ec2", "iam"}
    catalog = catalog_module.build_catalog([operations["ec2.DescribeVpcs"]])
    assert catalog.default_schema == "ec2"


@pytest.mark.parametrize(("configured", "expected"), [(None, "0"), ("1", "1"), ("0", "0")])
def test_http_entrypoint_disables_ambient_credentials_by_default(catalog_module, monkeypatch, configured, expected):
    import os

    from aws_worker import worker

    if configured is None:
        monkeypatch.delenv("VGI_AWS_AMBIENT_CREDENTIALS")
    else:
        monkeypatch.setenv("VGI_AWS_AMBIENT_CREDENTIALS", configured)
    monkeypatch.delenv("VGI_ORCHARD_HOSTED", raising=False)
    monkeypatch.setattr(sys, "argv", ["vgi-aws-worker", "--http", "--port", "5057"])
    main = Mock()
    monkeypatch.setattr(worker.AwsWorker, "main", main)
    worker.main()
    assert os.environ["VGI_AWS_AMBIENT_CREDENTIALS"] == expected
    assert main.call_count == 1


def test_hosted_mode_disables_ambient_credentials(catalog_module, monkeypatch):
    import os

    from aws_worker import worker

    monkeypatch.delenv("VGI_AWS_AMBIENT_CREDENTIALS")
    monkeypatch.setenv("VGI_ORCHARD_HOSTED", "1")
    monkeypatch.setattr(sys, "argv", ["vgi-aws-worker"])
    monkeypatch.setattr(worker.AwsWorker, "main", Mock())
    worker.main()
    assert os.environ["VGI_AWS_AMBIENT_CREDENTIALS"] == "0"


def test_stdio_entrypoint_keeps_ambient_credentials(catalog_module, monkeypatch):
    import os

    from aws_worker import worker

    monkeypatch.delenv("VGI_AWS_AMBIENT_CREDENTIALS")
    monkeypatch.delenv("VGI_ORCHARD_HOSTED", raising=False)
    monkeypatch.setattr(sys, "argv", ["vgi-aws-worker"])
    monkeypatch.setattr(worker.AwsWorker, "main", Mock())
    worker.main()
    assert "VGI_AWS_AMBIENT_CREDENTIALS" not in os.environ
