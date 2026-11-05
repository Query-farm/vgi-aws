import os
import shlex
from pathlib import Path

import haybarn
import pytest

pytestmark = pytest.mark.native


def test_sql_scan_filters_pagination_and_lateral_lookup():
    config = {}
    if directory := os.environ.get("VGI_TEST_EXTENSION_DIRECTORY"):
        config["extension_directory"] = directory
    # The client uses Haybarn 2.0; the worker retains the SDK's 1.5 filter engine.
    worker_python = os.environ.get(
        "VGI_TEST_WORKER_PYTHON", str(Path(__file__).resolve().parents[1] / ".venv/bin/python")
    )
    command = shlex.join([worker_python, str(Path(__file__).with_name("stub_worker.py"))])
    with haybarn.connect(config=config) as db:
        db.execute("LOAD vgi")
        db.execute("CREATE SECRET prod (TYPE s3, KEY_ID 'test-key', SECRET 'test-secret')")
        db.execute(
            "ATTACH 'aws' AS aws (TYPE vgi, LOCATION '"
            + command.replace("'", "''")
            + "', secret 'prod', regions 'us-east-1,eu-west-1')"
        )
        assert db.execute(
            "SELECT VpcId FROM aws.ec2.describe_vpcs WHERE _aws_region = 'us-east-1' AND VpcId = 'vpc-2'"
        ).fetchall() == [("vpc-2",)]
        assert db.execute(
            'SELECT t.id, d."Table".ItemCount FROM '
            "(VALUES (1, 'table'), (2, 'table'), (3, NULL)) t(id, name), "
            "LATERAL aws.dynamodb.describe_table(t.name, region := 'us-east-1') d ORDER BY t.id"
        ).fetchall() == [(1, 7), (2, 7)]
