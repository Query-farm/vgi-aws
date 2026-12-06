<p align="center">
  <a href="https://query.farm">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://query.farm/media-kit/logo/wordmark-dark.svg">
      <img src="https://query.farm/media-kit/logo/wordmark-light.svg" alt="Query.Farm" width="300">
    </picture>
  </a>
</p>

<h1 align="center">Query Every AWS Service — EC2, S3, IAM & 400 More — in DuckDB</h1>

<p align="center">
  <a href="https://github.com/Query-farm/vgi-aws/actions/workflows/ci.yml"><img src="https://github.com/Query-farm/vgi-aws/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
  <a href="https://github.com/Query-farm/vgi-aws/releases/latest"><img src="https://img.shields.io/github/v/release/Query-farm/vgi-aws?sort=semver&color=45632F" alt="Latest release"></a>
  <a href="https://query.farm/products/orchard/connectors/aws/"><img src="https://img.shields.io/badge/docs-Orchard-D9A441" alt="Documentation on Orchard"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-0BSD-blue" alt="License: 0BSD"></a>
  <a href="https://query.farm/vgi/"><img src="https://query.farm/media-kit/shields/vgi-worker.svg" alt="vgi worker: query.farm" height="20"></a>
</p>

<p align="center"><b>vgi-aws</b> · a <a href="https://query.farm/vgi/">VGI</a> worker by <a href="https://query.farm">Query.Farm</a> · powered by <a href="https://github.com/boto/botocore">botocore</a></p>

Every read-only operation of every AWS service is a DuckDB function, one schema per
service: **8,262 operations across 418 services**, generated from botocore's service
models. Operations with no required input are also tables, so `SELECT * FROM
aws.ec2.describe_vpcs` just works; lookups take identifiers as per-row arguments and work
in lateral joins. Queries fan out across regions, credentials come from DuckDB `s3`
secrets, and nothing it exposes can change state.

<p align="center">
  <a href="https://query.farm/products/orchard/connectors/aws/">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://query.farm/media-kit/products/orchard/orchard-banner-dark.png">
      <img src="https://query.farm/media-kit/products/orchard/orchard-banner-light.png" alt="Documentation and hosting on Orchard: every function and table with runnable examples; run it yourself or let Query.Farm host it" width="640">
    </picture>
  </a>
</p>

## Quick start

```sql
SET allow_extension_repositories = 'allowed';

CREATE EXTENSION REPOSITORY IF NOT EXISTS query_farm
    WITH PREFIX 'https://duckdb-extensions.query.farm';

INSTALL vgi FROM query_farm;
LOAD vgi FROM query_farm;
LOAD httpfs;

-- Your AWS credentials: static keys, a profile, SSO or an instance role.
CREATE SECRET (TYPE s3, PROVIDER credential_chain);

ATTACH 'aws' AS aws (
  TYPE vgi,
  LOCATION 'uvx --from git+https://github.com/Query-farm/vgi-aws@v0.1.0 vgi-aws-worker',
  regions 'us-east-1,eu-west-1'
);

-- VPCs in both regions
SELECT _aws_region, VpcId, CidrBlock, IsDefault
FROM aws.ec2.describe_vpcs
ORDER BY _aws_region;

-- Running instances, flattened out of their reservations
SELECT r._aws_region, i.InstanceId, i.InstanceType, i.State.Name AS state
FROM aws.ec2.describe_instances AS r, unnest(r.Instances) AS t(i)
WHERE i.State.Name = 'running';

-- Item counts of every DynamoDB table: a listing feeding a per-row lookup
SELECT t.name, d."Table".ItemCount
FROM (SELECT unnest(TableNames) AS name FROM aws.dynamodb.list_tables) AS t,
     aws.dynamodb.describe_table(t.name) AS d;
```

## How operations map to SQL

- `aws.<service>.<operation>`: names are botocore's (`ec2.describe_instances`). Column and
  argument names are AWS's own (`InstanceId`), not snake-cased.
- An operation with no required input is a table and a function of the same name.
  Optional inputs are named arguments: `describe_vpcs(Filters := '[{"Name": ...}]')`.
- An operation with required input is a function whose required inputs are positional and
  per-row, so it works with literals and in lateral joins. Looking up something that does
  not exist returns no rows.
- List, map and structure arguments are passed as JSON text. Arguments with an AWS enum
  declare their allowed values, so a typo fails when the query is bound.
- Rows are the items of the response's one list of structures. A response without exactly
  one is returned as one row per page, with each member a column.
- Recursive shapes, document types and empty structures are JSON text columns.
- Every result has an `_aws_region` column. Every column has a comment from the AWS docs,
  so `DESCRIBE` explains what it holds, without calling AWS.

## Accounts and credentials

One `ATTACH` is one account. Attach the worker again for another.

Credentials come from a DuckDB `s3` secret, which covers static keys, profiles, SSO and
instance roles through `PROVIDER credential_chain`. The `secret` option names the secret to
use; without it the worker uses the `s3` secret that applies to `s3://`. With no secret at
all, a local (stdio) worker falls back to botocore's own credential chain. An HTTP worker,
and one in Orchard hosted mode, never does: every caller must bring a secret.

## Regions

Most specific wins: the `region :=` argument, then a `WHERE _aws_region` filter, then the
`regions` ATTACH option, then the secret's region. `'all'` means every region the service
is in. Global services (IAM, Route 53, ...) are called once and report `aws-global`.

A multi-region query fails if any region fails. `region_errors 'skip'` (ATTACH option or
argument) drops the failing region's rows and logs a warning instead.

## ATTACH options

| Option | Meaning |
|---|---|
| `secret` | Name of the `s3` secret to use. |
| `regions` | Default regions: a comma-separated list, or `all`. |
| `region_errors` | `fail` (default) or `skip`. |
| `role_arn`, `external_id` | Assume this role with the secret's credentials. |
| `cache_ttl` | Seconds DuckDB may reuse a result. Default 0. Results holding credentials are never cached. |
| `endpoint_url` | Send calls to another endpoint (LocalStack, moto, a VPC endpoint). |

## Documentation

- **[Orchard: Query Every AWS Service in DuckDB](https://query.farm/products/orchard/connectors/aws/)**: every function and table, with examples, and setup for each way to run the worker (uvx, signed Docker image, or your own server).
- [Executed notebooks](notebooks/README.md): an EC2 ownership analysis against a local synthetic AWS.
- [AWS API documentation](https://docs.aws.amazon.com/): the reference for every operation, argument and response member.
- [What is VGI?](https://query.farm/vgi/): the protocol that connects workers like this one to DuckDB.

<p align="center">
  <a href="https://query.farm/vgi/"><img src="https://query.farm/media-kit/products/vgi/vgi-logo.png" alt="VGI: Vector Gateway Interface" width="160"></a>
</p>

## Development

```bash
make check        # everything CI runs: ruff, mypy, pydoclint, pytest, SQL tests over stdio/launch/http, vgi-lint
make test-unit    # offline unit tests (botocore stubs; network blocked)
make test-sql     # test/sql/*.test through DuckDB against a local moto server (TRANSPORT=stdio|launch|http)
make lint-explain # metadata report (vgi-lint), settings in vgi-lint.toml
make codegen      # regenerate src/aws_worker/manifest.json after changing the botocore pin
```

No test reaches AWS. `src/aws_worker/manifest.json` is generated by
`tools/generate_manifest.py` and committed: per operation, it records that the operation is
read-only, where its rows are, how it paginates and whether its result is sensitive. Types
are read from botocore, so botocore is pinned exactly to the version the manifest was made
from; bump the pin and run `make codegen` together. `VGI_AWS_SERVICES=ec2,iam` builds the
catalog for only those services, which starts in well under a second instead of about three.

## Support

Report bugs and request services at [GitHub issues](https://github.com/Query-farm/vgi-aws/issues).

## License

0BSD, see [LICENSE](LICENSE). Written by [Query.Farm](https://query.farm).

Copyright 2026 Query Farm LLC - https://query.farm
