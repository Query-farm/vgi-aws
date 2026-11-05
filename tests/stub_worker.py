"""Real stdio worker backed by botocore stubs; used only by protocol tests."""

import os
import socket

import botocore.session
from botocore.stub import Stubber

os.environ["VGI_AWS_SERVICES"] = "ec2,dynamodb"
os.environ["VGI_AWS_AMBIENT_CREDENTIALS"] = "0"
os.environ["AWS_EC2_METADATA_DISABLED"] = "true"
os.environ.pop("AWS_PROFILE", None)
os.environ.pop("AWS_DEFAULT_PROFILE", None)

from vgi_aws import credentials  # noqa: E402
from vgi_aws.worker import main  # noqa: E402


def forbidden(*args, **kwargs):
    raise AssertionError("Protocol fixture must not access the network")


socket.socket.connect = forbidden
socket.socket.connect_ex = forbidden
socket.create_connection = forbidden

session = botocore.session.get_session()
clients = {
    service: session.create_client(
        service, region_name="us-east-1", aws_access_key_id="testing", aws_secret_access_key="testing"
    )
    for service in ("ec2", "dynamodb")
}
ec2 = Stubber(clients["ec2"])
ec2.add_response("describe_vpcs", {"Vpcs": [{"VpcId": "vpc-1"}], "NextToken": "next"}, {})
ec2.add_response("describe_vpcs", {"Vpcs": [{"VpcId": "vpc-2"}]}, {"NextToken": "next"})
ec2.activate()
dynamodb = Stubber(clients["dynamodb"])
dynamodb.add_response(
    "describe_table", {"Table": {"TableName": "table", "ItemCount": 7}}, {"TableName": "table"}
)
dynamodb.activate()


def client(service, region, creds, options):
    assert region == "us-east-1", f"Unexpected region: {region}"
    assert creds.access_key == "test-key"
    assert creds.secret_key == "test-secret"
    return clients[service]


credentials.client = client

if __name__ == "__main__":
    main()
