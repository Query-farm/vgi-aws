from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pyarrow as pa
import pytest
from vgi.table_function import ResolvedSecrets, SecretsAccessor

from vgi_aws import credentials
from vgi_aws.credentials import Credentials, CredentialsError, from_secrets, request_secret
from vgi_aws.options import AttachOptions


def test_named_secret_requests_and_reads_arrow_values():
    options = AttachOptions(secret="prod")
    accessor = SecretsAccessor(None)
    request_secret(accessor, options)
    assert len(accessor.pending_lookups) == 1
    assert accessor.pending_lookups[0].secret_name == "prod"
    fields = {
        k: pa.scalar(v)
        for k, v in {
            "type": "s3",
            "key_id": "key",
            "secret": "secret",
            "session_token": "token",
            "region": "us-east-1",
        }.items()
    }
    result = from_secrets(ResolvedSecrets(prod=fields), options)
    assert result == Credentials("key", "secret", "token", "us-east-1", "secret prod")


def test_default_secret_uses_s3_scope_and_type():
    secrets = ResolvedSecrets(
        wrong={"type": "other", "scope": "s3://", "key_id": "wrong", "secret": "wrong"},
        scoped={"type": "s3", "scope": "s3://bucket/", "key_id": "bucket", "secret": "bucket"},
        default={"type": "s3", "scope": "s3://", "key_id": "key", "secret": "secret"},
    )
    assert from_secrets(secrets, AttachOptions()).access_key == "key"
    accessor = Mock()
    request_secret(accessor, AttachOptions())
    accessor.get.assert_called_once_with("s3", scope="s3://")


@pytest.mark.parametrize("secrets", [{}, {"prod": {"type": "other"}}, {"prod": {"type": "s3"}}])
def test_named_secret_never_falls_back_to_server_identity(secrets, monkeypatch):
    monkeypatch.setenv(credentials.AMBIENT_ENV, "1")
    with pytest.raises(CredentialsError):
        from_secrets(secrets, AttachOptions(secret="prod"))


def test_ambient_credentials_are_explicitly_controlled(monkeypatch):
    with pytest.raises(CredentialsError, match="No AWS credentials"):
        from_secrets(None, AttachOptions())
    monkeypatch.setenv(credentials.AMBIENT_ENV, "1")
    assert from_secrets(None, AttachOptions()).ambient


def test_client_cache_isolates_identity_region_and_endpoint(monkeypatch):
    session = Mock()
    session.create_client.side_effect = lambda *args, **kwargs: object()
    monkeypatch.setattr(credentials, "session", lambda: session)
    creds = Credentials("key", "secret", "token")
    first = credentials.client("s3", "us-east-1", creds, AttachOptions())
    assert credentials.client("s3", "us-east-1", creds, AttachOptions()) is first
    assert credentials.client("s3", "eu-west-1", creds, AttachOptions()) is not first
    assert credentials.client("s3", "us-east-1", Credentials("other", "secret"), AttachOptions()) is not first
    assert (
        credentials.client("s3", "us-east-1", creds, AttachOptions(endpoint_url="http://localhost"))
        is not first
    )
    assert session.create_client.call_count == 4


def test_assume_role_refreshes_before_expiry(monkeypatch):
    sts = Mock()
    now = datetime.now(UTC)
    sts.assume_role.return_value = {
        "Credentials": {
            "AccessKeyId": "assumed",
            "SecretAccessKey": "secret",
            "SessionToken": "token",
            "Expiration": now + timedelta(hours=1),
        }
    }
    monkeypatch.setattr(credentials, "_make_client", Mock(return_value=sts))
    monkeypatch.setattr(credentials.time, "time", lambda: now.timestamp())
    options = AttachOptions(role_arn="arn:aws:iam::123456789012:role/Reader", external_id="external")
    creds = Credentials("source", "secret")
    assert credentials._assume(creds, options, "aws-global").access_key == "assumed"
    credentials._assume(creds, options, "aws-global")
    sts.assume_role.assert_called_once_with(
        RoleArn=options.role_arn, RoleSessionName="vgi-aws", ExternalId="external"
    )
    monkeypatch.setattr(credentials.time, "time", lambda: (now + timedelta(minutes=56)).timestamp())
    credentials._assume(creds, options, "aws-global")
    assert sts.assume_role.call_count == 2
