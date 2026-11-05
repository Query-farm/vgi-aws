"""The AWS VGI worker: entry points.

CREATE SECRET (TYPE s3, PROVIDER credential_chain);
ATTACH 'aws' AS aws (TYPE vgi, LOCATION 'uvx vgi-aws', regions 'us-east-1,eu-west-1');
SELECT * FROM aws.ec2.describe_vpcs;
"""

from __future__ import annotations

import os
import sys

from vgi import Worker

from .catalog import AWS_CATALOG, AwsCatalog
from .credentials import AMBIENT_ENV


class AwsWorker(Worker):
    """Worker hosting the AWS catalog."""

    catalog = AWS_CATALOG
    catalog_interface = AwsCatalog


def main() -> None:
    """Run the worker over stdio (DuckDB spawns it as a subprocess)."""
    AwsWorker.main()


def main_http() -> None:
    """Run the worker as an HTTP server: ``main`` with ``--http``.

    A shared server never falls back to its own AWS credentials unless told to.
    """
    os.environ.setdefault(AMBIENT_ENV, "0")
    argv = sys.argv[1:]
    if "--http" not in argv:
        argv = ["--http", *argv]
    sys.argv = [sys.argv[0], *argv]
    AwsWorker.main()
