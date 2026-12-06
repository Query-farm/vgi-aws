"""The AWS VGI worker: entry point.

Run it:

    vgi-aws-worker                      # stdio: what DuckDB launches by default
    vgi-aws-worker --http --port 8000   # HTTP: for Docker / hosted deploys
    vgi-aws-worker --help

Attach it from DuckDB:

    CREATE SECRET (TYPE s3, PROVIDER credential_chain);
    ATTACH 'aws' (TYPE vgi, LOCATION '/abs/path/to/.venv/bin/vgi-aws-worker', regions 'us-east-1');
    SELECT * FROM aws.ec2.describe_vpcs;
"""

from __future__ import annotations

import os
import sys

from vgi import Worker

from .catalog import AWS_CATALOG, AwsCatalog
from .credentials import AMBIENT_ENV

#: Set by Orchard hosted mode; the worker then serves HTTP to many users.
HOSTED_ENV = "VGI_ORCHARD_HOSTED"


class AwsWorker(Worker):
    """Worker hosting the AWS catalog."""

    catalog = AWS_CATALOG
    catalog_interface = AwsCatalog


def main() -> None:
    """Console-script entry point: parse ``--http`` / ``--unix`` / logging flags and serve.

    A shared (HTTP or hosted) server never falls back to its own AWS credentials
    unless ``VGI_AWS_AMBIENT_CREDENTIALS=1`` says so: every caller must bring a secret.
    """
    if "--http" in sys.argv[1:] or os.environ.get(HOSTED_ENV, "") not in ("", "0"):
        os.environ.setdefault(AMBIENT_ENV, "0")
    AwsWorker.main()


if __name__ == "__main__":
    main()
