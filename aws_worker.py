# /// script
# requires-python = ">=3.13"
# dependencies = [
#     "vgi-python[http,haybarn]>=0.49.0,<0.50",
#     "vgi-rpc>=0.53.1",
#     "botocore==1.43.124",
#     "jmespath>=1.1.0,<2",
#     "pyarrow>=26.0.1",
# ]
# ///
"""Stdio entry point for the AWS VGI worker (``uv run``).

CREATE SECRET (TYPE s3, PROVIDER credential_chain);
ATTACH 'aws' AS aws (TYPE vgi, LOCATION 'uv run aws_worker.py');
"""

from __future__ import annotations

from vgi_aws.worker import AwsWorker, main

__all__ = ["AwsWorker", "main"]

if __name__ == "__main__":
    main()
