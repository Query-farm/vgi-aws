# /// script
# requires-python = ">=3.13"
# dependencies = [
#     "vgi-python[http,haybarn,oauth]>=0.49.0,<0.50",
#     "vgi-rpc[sentry]>=0.53.1",
#     "botocore==1.43.124",
#     "jmespath>=1.1.0,<2",
#     "pyarrow>=26.0.1",
# ]
# ///
"""HTTP entry point for the AWS VGI worker."""

from __future__ import annotations

from vgi_aws.worker import main_http

if __name__ == "__main__":
    main_http()
