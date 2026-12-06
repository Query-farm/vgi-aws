"""A local AWS for the SQL tests: a moto server seeded with a few known resources.

    python test/mock_aws/server.py      # prints PORT:<n> once listening

Every resource it creates is synthetic and lives only in this process. The seed
clients talk to the local endpoint with dummy credentials; nothing reaches AWS.
"""

from __future__ import annotations

import contextlib
import os
import signal
import sys
import threading

import botocore.session
from moto.server import ThreadedMotoServer

# Never let botocore (or moto) pick up a developer's real credentials or config.
for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN"):
    os.environ.pop(name, None)
os.environ["AWS_ACCESS_KEY_ID"] = "testing"
os.environ["AWS_SECRET_ACCESS_KEY"] = "testing"
os.environ["AWS_EC2_METADATA_DISABLED"] = "true"


def seed(endpoint: str) -> None:
    session = botocore.session.get_session()

    def client(service: str, region: str = "us-east-1"):
        return session.create_client(
            service,
            region_name=region,
            endpoint_url=endpoint,
            aws_access_key_id="testing",
            aws_secret_access_key="testing",
        )

    iam = client("iam")
    for user in ("alice", "bob", "carol"):
        iam.create_user(UserName=user, Path="/engineering/")
    for region, cidr in (("us-east-1", "10.10.0.0/16"), ("eu-west-1", "10.20.0.0/16")):
        ec2 = client("ec2", region)
        vpc = ec2.create_vpc(CidrBlock=cidr)["Vpc"]["VpcId"]
        ec2.create_tags(Resources=[vpc], Tags=[{"Key": "Name", "Value": f"test-{region}"}])
    dynamodb = client("dynamodb")
    for table in ("orders", "customers"):
        dynamodb.create_table(
            TableName=table,
            KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
    for i in range(3):
        dynamodb.put_item(TableName="orders", Item={"id": {"S": f"o-{i}"}})


def main() -> None:
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0)
    server.start()
    host, port = server.get_host_and_port()
    seed(f"http://{host}:{port}")
    print(f"PORT:{port}", flush=True)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    with contextlib.suppress(KeyboardInterrupt):
        stop.wait()
    server.stop()
    sys.exit(0)


if __name__ == "__main__":
    main()
