# vgi-aws

A read-only VGI worker exposing the AWS API to DuckDB. Python on botocore (not boto3).

## Layout

- `tools/generate_manifest.py` — builds `vgi_aws/manifest.json` from botocore's models. The
  `READ_PREFIXES` allowlist and `DENY` set there are the only gate on what is exposed.
- `vgi_aws/operations.py` — `Operation`: a manifest entry joined with its botocore model.
- `vgi_aws/shapes.py` — botocore shape to Arrow type; response value to Arrow value.
- `vgi_aws/runtime.py` — `make_scan` / `make_lateral`: one generic runtime for every operation.
- `vgi_aws/regions.py`, `credentials.py`, `options.py` — which regions, which identity, ATTACH options.
- `vgi_aws/catalog.py`, `worker.py` — catalog assembly and entry points.
- `aws_worker.py` (stdio), `serve.py` (HTTP) — PEP 723 entry scripts.

## Rules

- Read-only. Never widen `READ_PREFIXES` to a verb that can change state.
- The manifest is generated. Change the generator and run `make codegen`; do not edit the JSON.
- botocore is pinned exactly and must match the manifest. Bump both together.
- An operation that returns a cursor the generator cannot pair with an input is dropped, not
  exposed unpaged. A truncated result that looks complete is the worst outcome.
- Keep AWS member names verbatim for columns and arguments. Worker-added columns start `_aws_`.
- Startup builds ~8,000 function classes (about 5 s). Measure startup after touching
  `runtime.py` class construction or `catalog.py`.

## Testing against a mock

`uv run --with 'moto[server]' moto_server -p 5057`, then attach with
`endpoint_url 'http://127.0.0.1:5057'` and any `s3` secret.
