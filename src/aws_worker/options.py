"""ATTACH options: one attachment is one AWS account and a default set of regions.

    ATTACH 'aws' AS prod (TYPE vgi, LOCATION 'uvx vgi-aws',
        secret 'prod_keys', regions 'us-east-1,eu-west-1');

Options are validated at ATTACH and carried to every call in the attachment's
opaque data. None of them is a credential: credentials stay in DuckDB secrets.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from typing import Any

import pyarrow as pa
from vgi.catalog.attach_option import AttachOptionSpec

#: ``regions`` / ``region`` value meaning "every region the service is available in".
ALL_REGIONS = "all"
REGION_ERROR_MODES = ("fail", "skip")

_REGION = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d+$|^aws-global$")
_ROLE_ARN = re.compile(r"^arn:aws[a-z-]*:iam::\d{12}:role/.+$")


class OptionError(ValueError):
    """An ATTACH option or a per-call argument has an unusable value."""


def parse_regions(text: str | None, *, what: str) -> tuple[str, ...]:
    """``'us-east-1, eu-west-1'`` as a tuple; ``'all'`` as ``('all',)``; empty as ``()``."""
    parts = tuple(dict.fromkeys(p.strip().lower() for p in (text or "").split(",") if p.strip()))
    if ALL_REGIONS in parts:
        if len(parts) > 1:
            raise OptionError(f"{what}: 'all' cannot be combined with named regions")
        return parts
    bad = [p for p in parts if not _REGION.match(p)]
    if bad:
        raise OptionError(f"{what}: {bad[0]!r} is not an AWS region name (expected e.g. 'us-east-1')")
    return parts


def parse_error_mode(text: str | None, *, what: str) -> str:
    """``'fail'``, ``'skip'``, or ``''`` when unset."""
    mode = (text or "").strip().lower()
    if mode and mode not in REGION_ERROR_MODES:
        raise OptionError(f"{what}: expected 'fail' or 'skip', got {text!r}")
    return mode


@dataclass(frozen=True, slots=True)
class AttachOptions:
    """The options of one ``ATTACH``, as every call in it sees them."""

    secret: str = ""
    regions: tuple[str, ...] = ()
    region_errors: str = "fail"
    role_arn: str = ""
    external_id: str = ""
    cache_ttl: int = 0
    endpoint_url: str = ""

    @staticmethod
    def from_attach(options: dict[str, Any]) -> AttachOptions:
        """Validate the ATTACH options."""

        def text(key: str) -> str:
            value = options.get(key)
            return "" if value is None else str(value).strip()

        role_arn = text("role_arn")
        if role_arn and not _ROLE_ARN.match(role_arn):
            raise OptionError(f"role_arn: {role_arn!r} is not an IAM role ARN")
        if text("external_id") and not role_arn:
            raise OptionError("external_id is only used together with role_arn")
        cache_ttl = int(options.get("cache_ttl") or 0)
        if cache_ttl < 0:
            raise OptionError("cache_ttl: must be 0 (no caching) or a number of seconds")
        return AttachOptions(
            secret=text("secret"),
            regions=parse_regions(text("regions"), what="regions"),
            region_errors=parse_error_mode(text("region_errors"), what="region_errors") or "fail",
            role_arn=role_arn,
            external_id=text("external_id"),
            cache_ttl=cache_ttl,
            endpoint_url=text("endpoint_url"),
        )

    def to_bytes(self) -> bytes:
        """The options as the attachment's opaque data."""
        return json.dumps(asdict(self), separators=(",", ":")).encode()

    @staticmethod
    def from_bytes(data: bytes | None) -> AttachOptions:
        """The options from the attachment's opaque data (defaults when there is none)."""
        if not data:
            return AttachOptions()
        raw = json.loads(data.decode())
        raw["regions"] = tuple(raw.get("regions", ()))
        return AttachOptions(**raw)


ATTACH_OPTION_SPECS = [
    AttachOptionSpec(
        name="secret",
        desc="Name of the DuckDB `s3` secret holding this account's AWS credentials. "
        "Default: the s3 secret that applies to `s3://`.",
        type=pa.string(),
        default="",
    ),
    AttachOptionSpec(
        name="regions",
        desc="Regions every query fans out to by default, comma-separated (`us-east-1,eu-west-1`), "
        "or `all`. Default: the secret's region.",
        type=pa.string(),
        default="",
    ),
    AttachOptionSpec(
        name="region_errors",
        desc="What a failing region does to a multi-region query: `fail` (default) fails the query, "
        "`skip` drops that region's rows and logs a warning.",
        type=pa.string(),
        default="fail",
    ),
    AttachOptionSpec(
        name="role_arn",
        desc="IAM role to assume with the secret's credentials before every call.",
        type=pa.string(),
        default="",
    ),
    AttachOptionSpec(
        name="external_id",
        desc="External id passed when assuming `role_arn`.",
        type=pa.string(),
        default="",
    ),
    AttachOptionSpec(
        name="cache_ttl",
        desc="Seconds DuckDB may reuse a result without calling AWS again. Default 0: never. "
        "Results holding credentials are never cached.",
        type=pa.int64(),
        default=0,
    ),
    AttachOptionSpec(
        name="endpoint_url",
        desc="Send every call to this endpoint instead of AWS (LocalStack, a VPC endpoint).",
        type=pa.string(),
        default="",
    ),
]
