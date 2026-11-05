"""Offline fixtures: real AWS models and clients, with all network calls forbidden."""

import socket

import botocore.session
import pytest

from vgi_aws import credentials
from vgi_aws.operations import load_operations


@pytest.fixture(autouse=True)
def isolated_aws(monkeypatch, tmp_path):
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_PROFILE", raising=False)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "credentials"))
    monkeypatch.setenv(credentials.AMBIENT_ENV, "0")
    monkeypatch.setattr(credentials, "_clients", {})
    monkeypatch.setattr(credentials, "_assumed", {})
    monkeypatch.setattr(credentials, "_session", None)

    def forbidden(*args, **kwargs):
        raise AssertionError("Tests must not access the network")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)


@pytest.fixture(scope="session")
def operations():
    return {
        op.qualified: op
        for op in load_operations(services={"ec2", "s3", "iam", "sts", "dynamodb", "secretsmanager"})
    }


@pytest.fixture
def aws_client():
    clients = []

    def create(service):
        client = botocore.session.get_session().create_client(
            service,
            region_name="us-east-1",
            aws_access_key_id="testing",
            aws_secret_access_key="testing",
        )
        clients.append(client)
        return client

    yield create
    for client in clients:
        client.close()
