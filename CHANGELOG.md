# Changelog

## 0.1.0 (unreleased)

First release: a read-only VGI worker that exposes the AWS API to DuckDB.

- Every read-only operation of every AWS service (8,262 operations across 418 services,
  generated from botocore 1.43.124) is a function, one schema per service; operations
  with no required input are also tables.
- Multi-region fan-out (`regions`, `region :=`, `WHERE _aws_region`), DuckDB `s3` secrets,
  role assumption, opt-in result caching, custom endpoints.
- Discovery metadata for every catalog object: titles, categories, keywords, LLM and
  Markdown docs, example queries, column comments from the AWS docs, declared result
  schemas, and enum/range argument constraints. vgi-lint: 0 findings at `fail_on = "info"`
  (static; execution needs AWS credentials).
- HTTP and Orchard hosted mode never fall back to the worker's own AWS credentials.
- Adopted the vgi-starter-python v1.4.1 template: `src/` layout, `vgi-aws-worker` script,
  Makefile, CI (lint, unit, SQL over stdio/launch/http against moto, vgi-lint, Docker),
  signed release workflow, Docker image, agent test tasks.

Targets: vgi-python 0.55 · VGI protocol 3.4 · Haybarn 2.0.1rc3 · vgi-lint-check 2.x (unpinned)
