"""AWS credentials for a call, and the botocore clients made with them.

Credentials come from a DuckDB ``s3`` secret, which DuckDB resolves on the client
and sends with each query. That one mechanism covers static keys, SSO, profiles,
instance roles (``PROVIDER credential_chain``) and works the same whether the
worker runs as a subprocess or as a shared HTTP service:

    CREATE SECRET prod_keys (TYPE s3, PROVIDER credential_chain, PROFILE 'prod');

Which secret an attachment uses:

  1. the one named by the ``secret`` ATTACH option, else
  2. the ``s3`` secret that applies to ``s3://`` (what DuckDB itself would use), else
  3. botocore's own credential chain — only when the worker is a local subprocess.
     A shared server must never lend its own identity to a caller.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from typing import Any

import botocore.session
from botocore.client import BaseClient
from botocore.config import Config

from .options import AttachOptions

S3_SECRET_TYPE = "s3"
#: The scope a secret must cover to be the default: DuckDB's default scope for s3 secrets.
DEFAULT_SCOPE = "s3://"

#: Set to 0/1 to forbid/allow falling back to the worker's own AWS credentials.
#: Unset: allowed over stdio, forbidden over HTTP (see worker.main).
AMBIENT_ENV = "VGI_AWS_AMBIENT_CREDENTIALS"

_CONFIG = Config(
    user_agent_extra="vgi-aws",
    retries={"mode": "standard", "max_attempts": 5},
    connect_timeout=10,
    read_timeout=60,
    max_pool_connections=32,
)


class CredentialsError(RuntimeError):
    """No usable AWS credentials for this call."""


@dataclass(frozen=True, slots=True)
class Credentials:
    """Credentials for one call. ``access_key`` is empty for the ambient chain."""

    access_key: str = ""
    secret_key: str = ""
    session_token: str = ""
    region: str = ""  # the secret's region: the default region of last resort
    source: str = "ambient"

    @property
    def ambient(self) -> bool:
        """Whether these are the worker's own credential chain rather than a secret's keys."""
        return not self.access_key


def ambient_allowed() -> bool:
    """Whether the worker may fall back to its own AWS credential chain."""
    return os.environ.get(AMBIENT_ENV, "1") not in ("0", "false", "no", "")


def _text(fields: dict[str, Any], key: str) -> str:
    value: Any = fields.get(key)
    if hasattr(value, "as_py"):
        value = value.as_py()
    return "" if value is None else str(value)


def request_secret(secrets: Any, options: AttachOptions) -> None:
    """Ask DuckDB (at bind) for the secret this attachment uses."""
    if options.secret:
        secrets.get(S3_SECRET_TYPE, name=options.secret)
    else:
        secrets.get(S3_SECRET_TYPE, scope=DEFAULT_SCOPE)


def from_secrets(secrets: Any, options: AttachOptions) -> Credentials:
    """The credentials for a call, from the secrets DuckDB resolved for it."""
    resolved = secrets if secrets is not None else {}
    fields: dict[str, Any] | None
    if options.secret:
        fields = resolved.get(options.secret)
        if fields is None or _text(fields, "type") not in ("", S3_SECRET_TYPE):
            raise CredentialsError(
                f"ATTACH option secret '{options.secret}': no s3 secret with that name. "
                f"Create it with: CREATE SECRET {options.secret} (TYPE s3, PROVIDER credential_chain);"
            )
        source = f"secret {options.secret}"
    else:
        pick = getattr(resolved, "for_scope_of_type", None)
        fields = pick(DEFAULT_SCOPE, S3_SECRET_TYPE) if pick else None
        source = f"secret {_text(fields, 'name')}" if fields else ""

    if fields is None:
        if not ambient_allowed():
            raise CredentialsError(
                "No AWS credentials. Create a DuckDB secret, for example "
                "`CREATE SECRET (TYPE s3, PROVIDER credential_chain);`, or name one with the "
                "ATTACH option `secret`."
            )
        return Credentials()

    access_key, secret_key = _text(fields, "key_id"), _text(fields, "secret")
    if not access_key or not secret_key:
        raise CredentialsError(
            f"The s3 {source} holds no access key. If it uses PROVIDER credential_chain, the chain "
            "found no credentials when the secret was created."
        )
    return Credentials(
        access_key=access_key,
        secret_key=secret_key,
        session_token=_text(fields, "session_token"),
        region=_text(fields, "region"),
        source=source,
    )


_lock = threading.Lock()
_session: botocore.session.Session | None = None
_clients: dict[tuple[Any, ...], BaseClient] = {}
_assumed: dict[tuple[Any, ...], tuple[float, Credentials]] = {}
_MAX_CLIENTS = 256


def session() -> botocore.session.Session:
    """The process-wide botocore session (service models load once)."""
    global _session
    if _session is None:
        _session = botocore.session.get_session()
    return _session


def ambient_region() -> str:
    """The region botocore's own configuration chain selects, if any."""
    return session().get_config_variable("region") or ""


def _make_client(service: str, region: str, creds: Credentials, endpoint_url: str) -> BaseClient:
    key = (service, region, creds.access_key, creds.secret_key, creds.session_token, endpoint_url)
    with _lock:
        client = _clients.get(key)
        if client is None:
            if len(_clients) >= _MAX_CLIENTS:
                _clients.clear()
            kwargs: dict[str, Any] = {"region_name": region, "config": _CONFIG}
            if endpoint_url:
                kwargs["endpoint_url"] = endpoint_url
            if not creds.ambient:
                kwargs.update(
                    aws_access_key_id=creds.access_key,
                    aws_secret_access_key=creds.secret_key,
                    aws_session_token=creds.session_token or None,
                )
            client = _clients[key] = session().create_client(service, **kwargs)
    return client


def _assume(creds: Credentials, options: AttachOptions, region: str) -> Credentials:
    key = (creds.access_key, creds.session_token, options.role_arn, options.external_id)
    cached = _assumed.get(key)
    if cached and cached[0] - time.time() > 300:
        return cached[1]
    # STS is regional; the global endpoint only exists in the commercial partition.
    sts_region = region if region and region != "aws-global" else (creds.region or "us-east-1")
    sts = _make_client("sts", sts_region, creds, options.endpoint_url)
    request: dict[str, Any] = {"RoleArn": options.role_arn, "RoleSessionName": "vgi-aws"}
    if options.external_id:
        request["ExternalId"] = options.external_id
    granted = sts.assume_role(**request)["Credentials"]
    assumed = Credentials(
        access_key=granted["AccessKeyId"],
        secret_key=granted["SecretAccessKey"],
        session_token=granted["SessionToken"],
        region=creds.region,
        source=f"{options.role_arn} via {creds.source}",
    )
    _assumed[key] = (granted["Expiration"].timestamp(), assumed)
    return assumed


def client(service: str, region: str, creds: Credentials, options: AttachOptions) -> BaseClient:
    """A botocore client for ``service`` in ``region``, as the attachment's identity.

    Clients are cached per identity: creating one loads the service's endpoint rules.
    """
    if options.role_arn:
        creds = _assume(creds, options, region)
    return _make_client(service, region, creds, options.endpoint_url)
