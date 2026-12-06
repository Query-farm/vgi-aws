from dataclasses import replace

import pytest

from aws_worker import regions
from aws_worker.credentials import Credentials
from aws_worker.options import AttachOptions, OptionError, parse_regions


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (None, ()),
        ("", ()),
        (" US-EAST-1,eu-west-1,us-east-1 ", ("us-east-1", "eu-west-1")),
        ("ALL", ("all",)),
        ("aws-global", ("aws-global",)),
    ],
)
def test_parse_regions(text, expected):
    assert parse_regions(text, what="regions") == expected


@pytest.mark.parametrize("text", ["all,us-east-1", "invalid", "us-east-1;eu-west-1"])
def test_invalid_regions(text):
    with pytest.raises(OptionError):
        parse_regions(text, what="regions")


def test_attach_options_round_trip():
    options = AttachOptions.from_attach(
        {
            "secret": " prod ",
            "regions": "us-east-1,eu-west-1",
            "region_errors": "SKIP",
            "role_arn": "arn:aws:iam::123456789012:role/Reader",
            "external_id": "external",
            "cache_ttl": "60",
            "endpoint_url": "http://localhost:5057",
        }
    )
    assert options.secret == "prod"
    assert options.region_errors == "skip"
    assert options.cache_ttl == 60
    assert AttachOptions.from_bytes(options.to_bytes()) == options
    assert AttachOptions.from_bytes(None) == AttachOptions()


@pytest.mark.parametrize(
    "options",
    [
        {"role_arn": "bad"},
        {"external_id": "without-role"},
        {"cache_ttl": -1},
        {"region_errors": "ignore"},
        {"regions": "all,us-east-1"},
    ],
)
def test_invalid_attach_options(options):
    with pytest.raises(OptionError):
        AttachOptions.from_attach(options)


@pytest.mark.parametrize(
    ("argument", "filtered", "expected"),
    [
        ("ap-south-1", None, ["ap-south-1"]),
        ("us-east-1,eu-west-1", ["eu-west-1"], ["eu-west-1"]),
        (None, ["ap-south-1", "ap-south-1"], ["ap-south-1"]),
        (None, [], []),
        (None, None, ["us-east-1", "eu-west-1"]),
    ],
)
def test_region_precedence(operations, monkeypatch, argument, filtered, expected):
    monkeypatch.setattr(regions, "available_regions", lambda _: ("us-east-1", "eu-west-1"))
    assert (
        regions.resolve(
            operations["ec2.DescribeVpcs"],
            AttachOptions(regions=("us-east-1", "eu-west-1")),
            Credentials(region="us-west-2"),
            argument=argument,
            filtered=filtered,
        )
        == expected
    )


def test_all_and_account_wide_regions(operations, monkeypatch):
    monkeypatch.setattr(regions, "available_regions", lambda _: ("us-east-1", "eu-west-1"))
    options = AttachOptions(regions=("all",))
    assert regions.resolve(operations["ec2.DescribeVpcs"], options, Credentials()) == [
        "us-east-1",
        "eu-west-1",
    ]
    assert regions.resolve(operations["s3.ListBuckets"], options, Credentials()) == ["us-east-1"]
    assert regions.resolve(operations["iam.ListUsers"], options, Credentials()) == ["aws-global"]
    assert regions.resolve(operations["iam.ListUsers"], options, Credentials(), filtered=["us-east-1"]) == []
    monkeypatch.setattr(regions, "available_regions", lambda _: ())
    with pytest.raises(OptionError, match="lists no regions"):
        regions.resolve(operations["ec2.DescribeVpcs"], options, Credentials())


def test_region_fallback_requires_local_permission(operations, monkeypatch):
    op = operations["ec2.DescribeVpcs"]
    assert regions.resolve(op, AttachOptions(), Credentials(region="eu-west-1")) == ["eu-west-1"]
    monkeypatch.setattr(regions, "ambient_region", lambda: "us-west-2")
    with pytest.raises(OptionError, match="No AWS region"):
        regions.resolve(op, AttachOptions(), Credentials())
    monkeypatch.setenv("VGI_AWS_AMBIENT_CREDENTIALS", "1")
    assert regions.resolve(op, AttachOptions(), Credentials()) == ["us-west-2"]
    with pytest.raises(OptionError):
        regions.resolve(op, AttachOptions(), replace(Credentials(), access_key="explicit"))
