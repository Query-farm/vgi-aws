"""Which regions a call goes to.

Most specific wins:

  1. the call's ``region :=`` argument (``'us-east-1'``, a comma list, or ``'all'``),
  2. a ``WHERE _aws_region = ...`` / ``IN (...)`` filter on a scan,
  3. the attachment's ``regions`` option,
  4. the secret's region,
  5. botocore's configured region (local subprocess only).

A global service (IAM, Route 53, ...) is called once and labelled ``aws-global``.
An account-wide operation (``sts.get_caller_identity``, ``s3.list_buckets``) is not
fanned out: the attachment's first region answers for the account.
When the attachment's region list fans a query out, regions the service does not
exist in are left out: no call would have returned rows.
"""

from __future__ import annotations

from functools import cache

from .credentials import Credentials, ambient_allowed, ambient_region, session
from .operations import GLOBAL_REGION, Operation
from .options import ALL_REGIONS, AttachOptions, OptionError, parse_regions


@cache
def available_regions(service: str) -> tuple[str, ...]:
    """The commercial-partition regions botocore knows the service in."""
    return tuple(session().get_available_regions(service))


def _expand(regions: tuple[str, ...], op: Operation, *, what: str) -> tuple[str, ...]:
    if regions != (ALL_REGIONS,):
        return regions
    known = available_regions(op.service)
    if not known:
        raise OptionError(f"{what}: botocore lists no regions for {op.service}; name the regions instead")
    return known


def resolve(
    op: Operation,
    options: AttachOptions,
    creds: Credentials,
    *,
    argument: str | None = None,
    filtered: list[str] | None = None,
) -> list[str]:
    """The regions to call, in order. ``filtered`` is the pushed-down ``_aws_region`` values."""
    explicit = parse_regions(argument, what="region")
    if explicit:
        regions = list(_expand(explicit, op, what="region"))
        if filtered is not None:
            regions = [r for r in regions if r in filtered]
        return regions

    if op.is_global:
        return [GLOBAL_REGION] if filtered is None or GLOBAL_REGION in filtered else []

    if filtered is not None:
        # The query names its regions; that is more specific than the attachment's default.
        return list(dict.fromkeys(parse_regions(",".join(filtered), what="_aws_region")))

    if options.regions:
        regions = list(_expand(options.regions, op, what="regions"))
        known = available_regions(op.service)
        if known and len(regions) > 1:
            regions = [r for r in regions if r in known]
        # An account-wide operation answers the same from every region: ask one.
        return regions[:1] if op.once else regions

    if creds.region:
        return [creds.region]
    if creds.ambient and ambient_allowed() and ambient_region():
        return [ambient_region()]
    raise OptionError(
        f"No AWS region for {op.schema}.{op.name}. Pass region := 'us-east-1', set the ATTACH option "
        "`regions`, or give the secret a REGION."
    )
